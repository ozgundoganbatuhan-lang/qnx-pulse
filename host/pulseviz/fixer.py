"""pulseviz fix: from a kernel trace to a verified C patch.

  python3 -m pulseviz fix --src ../codelab/bugs/two_hop --target qemu --report fix.json
  python3 -m pulseviz fix trace.txt --src DIR --dry-run        # diagnose + proposed patch only

The loop, at most `max_attempts` (3) times:

  1. evidence  inversions.analyze() on the current kernel trace (message-passing
               and mutex episodes, priorities of waiter / holder / preemptor)
  2. propose   a patch for the C sources. Default: the deterministic patch
               catalog below, which needs no model and no API key. Optional:
               ClaudeProposer (only with --proposer claude and a key).
  3. build     qcc for QNX 8.0 (TargetRunner.build)
  4. run       the patched program on the target under tracelogger, the new
               dump comes back through traceprinter (TargetRunner.run)
  5. judge     inversions.gate(new trace, max_inversions=0). The proposer never
               decides success: the kernel trace does.

A patch that removes some episodes but not all is kept and the next attempt is
planned from the NEW trace (a fix can expose a second hop). A patch that does
not build or does not reduce the episodes is reverted.

Runners: QemuRunner drives the QNX 8.0 QEMU target of this repository
(scripts/run-qemu-docker.sh, serial console + the target's curl, because sshd
crashes under TCG); ReplayRunner re-uses traces recorded by a live run for
byte-identical sources (sha256 match) so the loop can be checked without QNX.
A replay is labelled as such everywhere.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from . import inversions as inv
from .heal import FLAG, find_fixed_priority

REPO = Path(__file__).resolve().parents[2]
MAX_ATTEMPTS = 3
_SRC_EXT = (".c", ".h")
_RESULT = re.compile(r"^RESULT\s+(.*)$", re.M)
CATALOG_LABEL = "deterministic patch catalog (no LLM, no API key)"


# ---- sources ---------------------------------------------------------------
def load_sources(src: str | Path) -> dict[str, str]:
    """{relative path: text} for the C files of a program directory (or one file)."""
    p = Path(src)
    if p.is_file():
        return {p.name: p.read_text(encoding="utf-8")}
    files = sorted(f for f in p.rglob("*") if f.suffix in _SRC_EXT and f.is_file())
    if not files:
        raise FileNotFoundError(f"no .c/.h files under {src}")
    return {f.relative_to(p).as_posix(): f.read_text(encoding="utf-8") for f in files}


def source_hash(files: dict[str, str]) -> str:
    h = hashlib.sha256()
    for name in sorted(files):
        h.update(name.encode() + b"\0" + files[name].encode() + b"\0")
    return h.hexdigest()


def unified_diff(old: dict[str, str], new: dict[str, str]) -> str:
    out = []
    for name in sorted(set(old) | set(new)):
        a, b = old.get(name, ""), new.get(name, "")
        if a != b:
            out += difflib.unified_diff(a.splitlines(True), b.splitlines(True), f"a/{name}", f"b/{name}", n=2)
    return "".join(out)


def apply_unified_diff(files: dict[str, str], diff: str) -> dict[str, str]:
    """Apply a unified diff (as written by a model) to in-memory files. Raises ValueError on mismatch."""
    out = dict(files)
    cur = None
    lines = diff.splitlines()
    i = 0
    while i < len(lines):
        ln = lines[i]
        if ln.startswith("+++ "):
            name = ln[4:].split("\t")[0].strip()
            name = name[2:] if name.startswith(("a/", "b/")) else name
            if name not in out:
                raise ValueError(f"patch touches unknown file {name!r}")
            cur = name
            i += 1
            continue
        m = re.match(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", ln)
        if m and cur:
            src = out[cur].splitlines(True)
            start = int(m[1]) - 1 if int(m[1]) > 0 else 0
            old_chunk, new_chunk = [], []
            i += 1
            while i < len(lines) and not lines[i].startswith(("@@ ", "--- ", "+++ ")):
                h = lines[i]
                if h.startswith("\\"):
                    i += 1
                    continue
                tag, body = (h[:1], h[1:]) if h else (" ", "")
                if tag in (" ", "-"):
                    old_chunk.append(body)
                if tag in (" ", "+"):
                    new_chunk.append(body)
                i += 1
            stripped = [s.rstrip("\n") for s in src]
            pos = _find_chunk(stripped, old_chunk, start)
            if pos < 0:
                raise ValueError(f"hunk at line {start + 1} of {cur} does not match the source")
            nl = [s + "\n" for s in new_chunk]
            src[pos:pos + len(old_chunk)] = nl
            out[cur] = "".join(src)
            continue
        i += 1
    if out == files:
        raise ValueError("patch changes nothing")
    return out


def _find_chunk(src: list[str], chunk: list[str], hint: int) -> int:
    n = len(chunk)
    order = sorted(range(0, max(len(src) - n + 1, 0)), key=lambda k: abs(k - hint))
    for k in order:
        if src[k:k + n] == chunk:
            return k
    return -1


def parse_result(output: str) -> dict:
    """The RESULT line the training programs print: key=value pairs."""
    m = None
    for m in _RESULT.finditer(output or ""):
        pass
    if not m:
        return {}
    d = {}
    for kv in m[1].split():
        k, _, v = kv.partition("=")
        d[k] = int(v) if v.isdigit() else v
    return d


# ---- evidence ----------------------------------------------------------------
def _inheritance(e: dict) -> str:
    """How the holder's priority moved during ONE wait, relative to the waiter's priority.

      not-inherited  the holder never reached the waiter's priority while the waiter was blocked: nothing
                     passed the waiter's priority on (fixed-priority channel, PTHREAD_PRIO_NONE mutex)
      dropped        the holder did reach it (inheritance worked) but was below it again before the wait
                     ended: something lowered the boosted holder (a priority change while serving)
      late           the holder reached the waiter's priority only at the end: a second hop or a late boost
      late-startup   a late boost of a server thread that had never been RECEIVE-blocked before the wait (the trace
                     saw it created): QNX associates a thread with a channel at its first MsgReceive and can boost
                     only associated threads, so a request sent before that waits at the thread's own priority

    Decided per wait from the trace itself. The thread's own base priority is NOT used: a server that set
    its own priority to 12 is not "boosted" just because the trace first saw it at the default 10."""
    s, cprio = e["server"], e["client"]["priority"]
    at_reply = s.get("priority_at_reply", s["priority"])
    peak = s.get("peak_priority", max(s["priority"], at_reply))
    if at_reply >= cprio:
        if e.get("kind", "message") == "message" and s.get("received_before") is False:
            return "late-startup"
        return "late"
    return "dropped" if peak >= cprio else "not-inherited"


def evidence(res: dict) -> dict:
    """What the detector proved, condensed for the planner."""
    eps = res.get("episodes", [])
    kinds: dict = {}
    for e in eps:
        k = e.get("kind", "message")
        d = kinds.setdefault(k, {"episodes": 0, "waiter_priority": 0, "holder_priority": 99,
                                 "holder_base_priority": 99, "preemptor_priority": 0, "inversion_us": 0.0,
                                 "inheritance": {}})
        d["episodes"] += 1
        d["waiter_priority"] = max(d["waiter_priority"], e["client"]["priority"])
        d["holder_priority"] = min(d["holder_priority"], e["server"]["priority"])
        base = e["server"].get("base_priority", e["server"]["priority"])
        d["holder_base_priority"] = min(d["holder_base_priority"], base)
        d["preemptor_priority"] = max([d["preemptor_priority"]] + [p["priority"] for p in e["preemptors"]])
        d["inversion_us"] += e["inversion_us"]
        how = _inheritance(e)
        d["inheritance"][how] = d["inheritance"].get(how, 0) + 1
    for d in kinds.values():
        d["inversion_us"] = round(d["inversion_us"], 3)
    return {"inversions": res.get("inversions", 0), "kinds": kinds,
            "hints": sorted({e["hint"].split(" Another ")[0] for e in eps})[:4]}


# ---- the deterministic patch catalog -----------------------------------------
@dataclass
class Candidate:
    fix_id: str
    title: str
    rationale: str
    files: dict                  # patched sources
    diff: str
    proposer: str = "catalog"
    where: list = field(default_factory=list)
    kind: str | None = None      # episode kind the fix targets ("message" / "mutex"); None = all

    @property
    def key(self) -> str:
        return self.fix_id + ":" + source_hash(self.files)[:16]


_PROTO = re.compile(r"(pthread_mutexattr_setprotocol\s*\(\s*([^,]+?)\s*,\s*)(PTHREAD_PRIO_NONE|PTHREAD_PRIO_PROTECT)(\s*\))")
_CEIL = re.compile(r"(pthread_mutexattr_setprioceiling\s*\(\s*[^,]+?\s*,\s*)(\d+)(\s*\))")
_COMMENT = re.compile(r"^\s*(\*|//|/\*)")
_NONE = re.compile(r"\bPTHREAD_PRIO_NONE\b")


def _edit_lines(files: dict, edit) -> tuple[dict, list]:
    """edit(line) -> new line or None. Applied to every non-comment line of every file."""
    out, where = {}, []
    for name, text in files.items():
        lines = text.splitlines(True)
        for n, line in enumerate(lines):
            if _COMMENT.match(line):
                continue
            new = edit(line)
            if new is not None and new != line:
                lines[n] = new
                where.append({"file": name, "line": n + 1, "before": line.strip(), "after": new.strip()})
        out[name] = "".join(lines)
    return out, where


def _drop_fixed_flag(line: str) -> str | None:
    if FLAG not in line:
        return None
    new = re.sub(r"\s*\|\s*" + FLAG + r"\b", "", line)
    new = re.sub(FLAG + r"\s*\|\s*", "", new)
    new = re.sub(r"\b" + FLAG + r"\b", "0", new)
    return new


def fix_channel_inherit(ev: dict, files: dict) -> Candidate | None:
    """Evidence: message waits in which the server never reached the client's priority. Source: the
    _NTO_CHF_FIXED_PRIORITY channel flag, in any spelling (ChannelCreate, ChannelCreate_r, name_attach flags,
    a #define), on every non-comment line."""
    k = ev["kinds"].get("message")
    if not k or not k["inheritance"].get("not-inherited"):
        return None
    patched, where = _edit_lines(files, _drop_fixed_flag)
    if not where:
        return None
    return Candidate(
        "channel-inherit", f"Remove {FLAG} from the server's channel",
        f"{k['episodes']} message-passing episode(s): a priority-{k['waiter_priority']} client waited on a server "
        f"that stayed at priority {k['holder_priority']} while priority {k['preemptor_priority']} ran. The channel "
        f"flag disables QNX priority inheritance; without it the kernel runs the server at the client's priority.",
        patched, unified_diff(files, patched), where=where, kind="message")


def _to_inherit(line: str) -> str | None:
    """PTHREAD_PRIO_NONE / PTHREAD_PRIO_PROTECT in a setprotocol call, or PTHREAD_PRIO_NONE anywhere else (a
    protocol kept in a variable or a table, a SyncTypeCreate attribute): the token only means "this mutex does
    not pass the waiter's priority on", wherever it is spelled."""
    if _PROTO.search(line):
        return _PROTO.sub(r"\1PTHREAD_PRIO_INHERIT\4", line)
    if _NONE.search(line):
        return _NONE.sub("PTHREAD_PRIO_INHERIT", line)
    return None


def fix_mutex_inherit(ev: dict, files: dict) -> Candidate | None:
    k = ev["kinds"].get("mutex")
    if not k:
        return None
    patched, where = _edit_lines(files, _to_inherit)
    if not where:
        return None
    return Candidate(
        "mutex-prio-inherit", "Give the mutex priority inheritance (PTHREAD_PRIO_INHERIT)",
        f"{k['episodes']} mutex episode(s): a priority-{k['waiter_priority']} thread waited for a lock whose holder "
        f"ran at priority {k['holder_priority']} while priority {k['preemptor_priority']} ran. PTHREAD_PRIO_INHERIT "
        "(the QNX default) boosts the holder to the highest waiter until it unlocks.",
        patched, unified_diff(files, patched), where=where, kind="mutex")


def fix_mutex_ceiling(ev: dict, files: dict) -> Candidate | None:
    """PTHREAD_PRIO_PROTECT with a ceiling at the highest waiter's priority (raise an existing ceiling, or
    switch PTHREAD_PRIO_NONE to PROTECT and add the ceiling right after the protocol call)."""
    k = ev["kinds"].get("mutex")
    if not k:
        return None
    ceiling = k["waiter_priority"]
    patched, where = _edit_lines(files, lambda l: _CEIL.sub(lambda m: f"{m[1]}{ceiling}{m[3]}", l)
                                 if (m := _CEIL.search(l)) and int(m[2]) < ceiling else None)
    if not where:
        def add(line):
            m = _PROTO.search(line)
            if not m or m[3] != "PTHREAD_PRIO_NONE":
                return None
            indent = re.match(r"\s*", line)[0]
            return (_PROTO.sub(r"\1PTHREAD_PRIO_PROTECT\4", line).rstrip("\n") + "\n"
                    + f"{indent}pthread_mutexattr_setprioceiling({m[2]}, {ceiling});\n")
        patched, where = _edit_lines(files, add)
    if not where:
        return None
    return Candidate(
        "mutex-prio-ceiling", f"Priority ceiling: PTHREAD_PRIO_PROTECT at priority {ceiling}",
        f"{k['episodes']} mutex episode(s); the holder ran at priority {k['holder_priority']}, below the preempting "
        f"priority {k['preemptor_priority']}. A ceiling equal to the highest locker ({ceiling}) runs every holder "
        "above the preemptor (alternative to inheritance; every locker must stay at or below the ceiling).",
        patched, unified_diff(files, patched), where=where, kind="mutex")


# A thread changing its OWN priority: pthread_setschedprio/pthread_setschedparam on pthread_self(),
# SchedSet/SchedSet_r/setprio on pid 0 (or getpid()) and tid 0.
_SELF_PRIO = re.compile(r"\b(?:pthread_setschedprio|pthread_setschedparam)\s*\(\s*pthread_self\s*\(\s*\)"
                        r"|\b(?:SchedSet|SchedSet_r)\s*\(\s*(?:0|getpid\s*\(\s*\))\s*,\s*0\s*,"
                        r"|\bsetprio\s*\(\s*0\s*,")
_RECEIVE = re.compile(r"\bMsgReceivev?(?:_r)?\s*\(")
_REPLY = re.compile(r"\bMsg(?:Reply|Replyv|Error|Errorv)(?:_r)?\s*\(")
_CALL = re.compile(r"\b([A-Za-z_]\w*)\s*\(")
_C_WORDS = {"if", "while", "for", "switch", "return", "sizeof", "do"}


def _functions(text: str) -> list[tuple[str, int, int]]:
    """(name, first body line, last body line) of every top-level function body, by brace depth.
    Good enough for the sources this catalog patches; strings and comments with braces are ignored roughly."""
    out, depth, start, name = [], 0, None, None
    lines = text.splitlines()
    for n, line in enumerate(lines):
        code = re.sub(r'"(\\.|[^"\\])*"', '""', line.split("//")[0])
        if _COMMENT.match(line):
            continue
        if depth == 0:
            m = re.search(r"\b([A-Za-z_]\w*)\s*\([^;]*$", code)
            if m and m[1] not in _C_WORDS:
                name = m[1]
        for ch in code:
            if ch == "{":
                if depth == 0:
                    start = n
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0 and start is not None:
                    out.append((name or "?", start, n))
                    start = None
    return out


def _call_span(line: str, pos: int) -> int:
    """Index just past the closing parenthesis of the call whose '(' follows pos."""
    i = line.index("(", pos)
    depth = 0
    for j in range(i, len(line)):
        depth += {"(": 1, ")": -1}.get(line[j], 0)
        if depth == 0:
            return j + 1
    return -1


def _drop_call(line: str, m: re.Match) -> str | None:
    """Remove ONE priority-change call from a line: `call(...);` -> `(void)0;`, `x = call(...)` -> `x = 0`."""
    end = _call_span(line, m.start())
    if end < 0:
        return None                                    # call spans lines: leave it, the rule reports nothing
    call = line[m.start():end]
    note = " /* pulseviz fix: removed " + re.sub(r"\s+", " ", call.split("(")[0]) + "(), it cancelled the client's inherited priority */"
    rest = line[end:]
    head = line[:m.start()].rstrip()
    statement = head == "" or head.endswith((")", "{", "}", ";")) or re.search(r"\belse$", head)
    if statement and rest.lstrip().startswith(";"):
        return line[:m.start()] + "(void)0;" + note + rest.lstrip()[1:]
    return line[:m.start()] + "0" + rest.rstrip("\n") + note + "\n"


def fix_server_prio_drop(ev: dict, files: dict) -> Candidate | None:
    """Evidence: message waits in which the server DID reach the client's priority (inheritance worked) and
    then ran below it again before replying. In QNX the server runs at the client's priority from MsgReceive
    to MsgReply; a priority change the server makes on itself in between replaces that priority.
    Source: a self priority change (pthread_setschedprio / pthread_setschedparam on pthread_self(), SchedSet /
    setprio on the calling thread), or a call to a function of the same sources that makes one, placed
    between MsgReceive and the next MsgReply/MsgError of a function. Fix: remove that call; the server keeps
    the priority the kernel gave it for the request, and its own priority again after the reply."""
    k = ev["kinds"].get("message")
    if not k or not k["inheritance"].get("dropped"):
        return None
    # functions of these sources whose body changes the calling thread's priority (one level of helpers)
    setters = set()
    for text in files.values():
        lines = text.splitlines()
        for fname, a, b in _functions(text):
            if any(_SELF_PRIO.search(l) for l in lines[a:b + 1] if not _COMMENT.match(l)):
                setters.add(fname)
    helper = re.compile(r"\b(" + "|".join(map(re.escape, sorted(setters))) + r")\s*\(") if setters else None
    out, where = {}, []
    for name, text in files.items():
        lines = text.splitlines(True)
        for fname, a, b in _functions(text):
            serving = False
            for n in range(a, b + 1):
                line = lines[n]
                if _COMMENT.match(line):
                    continue
                if _RECEIVE.search(line):
                    serving = True
                    continue
                if serving and _REPLY.search(line):
                    serving = False
                    continue
                if not serving:
                    continue
                m = _SELF_PRIO.search(line) or next(
                    (h for h in (helper.finditer(line) if helper else ()) if h[1] != fname), None)
                if m:
                    new = _drop_call(line, m)
                    if new and new != line:
                        where.append({"file": name, "line": n + 1, "before": line.strip(), "after": new.strip()})
                        lines[n] = new
        out[name] = "".join(lines)
    if not where:
        return None
    return Candidate(
        "server-keep-inherited-priority", "Do not change the server's priority while it serves a client",
        f"{k['inheritance']['dropped']} message-passing episode(s): the server reached the client's priority "
        f"({k['waiter_priority']}) when it received the request, then ran at {k['holder_priority']} before replying "
        f"while priority {k['preemptor_priority']} ran. A priority change the server makes on itself between "
        "MsgReceive and MsgReply replaces the priority it inherited from the client.",
        out, unified_diff(files, out), where=where, kind="message")


# ---- start-up ordering: a server thread must be RECEIVE-blocked before clients send ----------------------
_THREAD_CREATE = re.compile(r"\bpthread_create\s*\(")
# where a thread blocks to receive: MsgReceive itself, or the dispatch layer that calls it (resource managers)
_RECEIVE_POINT = re.compile(r"\b(?:MsgReceivev?(?:_r)?|dispatch_block|resmgr_block)\s*\(")
_HELPER = "pulseviz_wait_receive_ready"
_HELPER_SRC = """
/* pulseviz fix (server-receive-ready): QNX boosts a server thread for a channel only once the thread is
 * associated with it, at its first MsgReceive() (System Architecture, "Server boost"). A request sent before
 * that waits at the server's own priority, below any mid-priority thread. Block the creator until the new
 * thread is RECEIVE-blocked (procfs DCMD_PROC_TIDSTATUS), at most ~2 s; then clients can start. */
#include <devctl.h>
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <string.h>
#include <sys/procfs.h>
#include <sys/states.h>
#include <time.h>
#include <unistd.h>
static void %s(pthread_t tid)
{
    int fd = open("/proc/self/ctl", O_RDONLY);
    if (fd == -1)
        return;
    for (int polls = 0; polls < 4000; polls++) {
        procfs_status st;
        memset(&st, 0, sizeof st);
        st.tid = tid;
        if (devctl(fd, DCMD_PROC_TIDSTATUS, &st, sizeof st, NULL) != EOK || st.tid != tid)
            break;                                 /* thread gone: nothing to wait for */
        if (st.state == STATE_RECEIVE)
            break;
        struct timespec ts = { 0, 500000 };
        nanosleep(&ts, NULL);
    }
    close(fd);
}
""" % _HELPER


def _split_args(text: str) -> list[str]:
    """Top-level comma split of a call's argument text."""
    out, depth, cur = [], 0, ""
    for ch in text:
        depth += {"(": 1, "[": 1, "{": 1, ")": -1, "]": -1, "}": -1}.get(ch, 0)
        if ch == "," and depth == 0:
            out.append(cur.strip())
            cur = ""
        else:
            cur += ch
    out.append(cur.strip())
    return out


def _receivers(files: dict) -> set:
    """Functions of these sources that reach MsgReceive (or dispatch_block/resmgr_block, which call it), directly or
    through other functions of the sources (transitive over the call graph: a server loop in a helper still counts).
    Threads a library creates (thread_pool_create) are not visible here: no pthread_create in the sources."""
    body, calls = {}, {}
    for text in files.values():
        lines = text.splitlines()
        for fname, a, b in _functions(text):
            code = [l for l in lines[a:b + 1] if not _COMMENT.match(l)]
            body[fname] = any(_RECEIVE_POINT.search(l) for l in code)
            calls[fname] = {m[1] for l in code for m in _CALL.finditer(l)} - {fname}
    found = {f for f, direct in body.items() if direct}
    while True:
        more = {f for f, cs in calls.items() if f not in found and cs & found}
        if not more:
            return found
        found |= more


def fix_server_receive_ready(ev: dict, files: dict) -> Candidate | None:
    """Evidence: message waits classified late-startup: the server thread reached the client's priority only when
    it first received, and the trace shows it had never been RECEIVE-blocked before the client sent (a start-up
    race; QNX can boost only a thread associated with the channel, i.e. after its first MsgReceive).
    Source: every pthread_create() whose start routine reaches MsgReceive (directly or via helpers), written as
    one statement on one line. Fix: right after it, block the creator until the new thread is RECEIVE-blocked
    (procfs DCMD_PROC_TIDSTATUS). The class fix is start-up ORDERING; it does not change any priority, flag or
    scheduling policy, and costs one wait per server thread at start-up."""
    k = ev["kinds"].get("message")
    if not k or not k["inheritance"].get("late-startup"):
        return None
    servers = _receivers(files)
    if not servers or any(_HELPER in t for t in files.values()):
        return None
    out, where = {}, []
    for name, text in files.items():
        lines = text.splitlines(True)
        added = []
        for n, line in enumerate(lines):
            if _COMMENT.match(line) or not (m := _THREAD_CREATE.search(line)):
                continue
            end = _call_span(line, m.start())
            head, rest = line[:m.start()].strip(), line[end:].strip() if end > 0 else ""
            if end < 0 or rest != ";" or not (head == "" or re.fullmatch(r"[A-Za-z_][\w.\->\[\]]*\s*=", head)):
                continue                               # not a plain one-line statement: leave it, report nothing
            args = _split_args(line[line.index("(", m.start()) + 1:end - 1])
            if len(args) != 4 or args[2].lstrip("&").strip() not in servers:
                continue
            tid = args[0]
            if tid in ("NULL", "0", "nullptr"):
                continue                               # the thread id is not kept: cannot wait for it
            tid = tid[1:].strip() if tid.startswith("&") else f"*({tid})"
            indent = re.match(r"\s*", line)[0]
            # one compound statement on the same line: still ONE statement where the call was the body of a
            # brace-less for/while/if (round 6: a new line after it fell outside the loop and broke the build)
            added.append((n, f"{indent}{{ {line.strip()} {_HELPER}({tid}); }}  /* pulseviz fix: "
                             f"{args[2].lstrip('&').strip()}() must be RECEIVE-blocked before any client sends */\n"))
        if not added:
            out[name] = text
            continue
        for n, new in added:
            lines[n] = new
        last_inc = max((i for i, l in enumerate(lines) if l.lstrip().startswith("#include")), default=-1)
        lines.insert(last_inc + 1, _HELPER_SRC)
        out[name] = "".join(lines)
        final = out[name].splitlines()
        orig = {new.strip(): text.splitlines()[n].strip() for n, new in added}
        for i, l in enumerate(final):
            if _HELPER + "(" in l:
                where.append({"file": name, "line": i + 1, "before": orig.get(l.strip(), ""), "after": l.strip()})
    if not where:
        return None
    where.sort(key=lambda w: (w["file"], w["line"]))
    return Candidate(
        "server-receive-ready", "Start clients only after each server thread is RECEIVE-blocked",
        f"{k['inheritance']['late-startup']} message-passing episode(s): a priority-{k['waiter_priority']} client sent "
        f"before the server thread's first MsgReceive; the server waited READY at priority {k['holder_priority']} "
        f"while priority {k['preemptor_priority']} ran and was boosted only when it received. QNX associates a "
        "thread with a channel at its first MsgReceive and can boost only associated threads; waiting for each "
        "server thread to be RECEIVE-blocked closes that window.",
        out, unified_diff(files, out), where=where, kind="message")


# Ordered: the first rule that matches the evidence and the source is tried first.
CATALOG = (fix_channel_inherit, fix_server_prio_drop, fix_mutex_inherit, fix_mutex_ceiling, fix_server_receive_ready)


def catalog_candidates(ev: dict, files: dict) -> list[Candidate]:
    """Every catalog fix that the evidence supports AND that finds its pattern in the source, in catalog order
    (least invasive first: inheritance before a ceiling)."""
    return [c for c in (rule(ev, files) for rule in CATALOG) if c is not None]


def source_notes(files: dict, ev: dict) -> list[str]:
    """Suspicious lines the trace has NOT (yet) implicated: reported, never patched without evidence."""
    notes = []
    for name, text in files.items():
        for n, line in enumerate(text.splitlines(), 1):
            if _COMMENT.match(line):
                continue
            if "PTHREAD_PRIO_NONE" in line and "mutex" not in ev["kinds"]:
                notes.append(f"{name}:{n} uses PTHREAD_PRIO_NONE; the trace this attempt was planned from "
                             "shows no mutex episode, so it is not patched (yet)")
            if FLAG in line and "message" not in ev["kinds"]:
                notes.append(f"{name}:{n} uses {FLAG}; the trace this attempt was planned from shows no "
                             "message-passing episode, so it is not patched (yet)")
    return notes


class CatalogProposer:
    kind = "catalog"
    label = CATALOG_LABEL

    def propose(self, ev: dict, files: dict, tried: set, history: list) -> Candidate | None:
        for c in catalog_candidates(ev, files):
            if c.key not in tried:
                return c
        return None


# ---- optional: Claude proposes the patch (needs --proposer claude AND a key) --------
CLAUDE_MODEL = "claude-opus-5-5"
_CLAUDE_SYSTEM = (
    "You fix priority inversions in QNX Neutrino 8.0 C programs. You get the detector's evidence from a "
    "kernel trace (waiter, holder and preemptor priorities per episode), the program's C sources and the "
    "results of earlier attempts. Call propose_patch once with the smallest unified diff (paths a/<file>, "
    "b/<file>) that removes the inversion without changing what the program computes. Prefer QNX "
    "mechanisms: priority inheritance on channels and mutexes, or a priority ceiling. Never add busy loops."
)
_PATCH_TOOL = {
    "name": "propose_patch",
    "description": "Propose one unified diff against the given C sources.",
    "input_schema": {"type": "object", "properties": {
        "fix_id": {"type": "string", "description": "short id, e.g. mutex-prio-inherit"},
        "title": {"type": "string"},
        "rationale": {"type": "string", "description": "why this removes the observed episodes"},
        "unified_diff": {"type": "string"}},
        "required": ["fix_id", "title", "rationale", "unified_diff"]},
}


class ClaudeProposer:
    """Optional LLM proposer. Off by default; the loop, the build, the trace and the gate are the same."""
    kind = "claude"

    def __init__(self, client=None, model: str = CLAUDE_MODEL, cost_log: str | Path | None = None):
        if client is None:
            if not os.environ.get("ANTHROPIC_API_KEY"):
                raise RuntimeError("--proposer claude needs ANTHROPIC_API_KEY; the default catalog needs no key")
            import anthropic                     # optional dependency
            client = anthropic.Anthropic()
        self.client, self.model = client, model
        self.label = f"Claude ({model}) via API"
        self.cost_log = Path(cost_log) if cost_log else REPO / ".cache" / "fixer" / "costs.jsonl"

    def propose(self, ev: dict, files: dict, tried: set, history: list) -> Candidate | None:
        msg = {"evidence": ev, "sources": files,
               "earlier_attempts": [{k: a.get(k) for k in ("fix_id", "verdict", "inversions_after", "build_ok")}
                                    for a in history]}
        resp = self.client.messages.create(
            model=self.model, max_tokens=4000, system=_CLAUDE_SYSTEM, tools=[_PATCH_TOOL],
            tool_choice={"type": "tool", "name": "propose_patch"},
            messages=[{"role": "user", "content": json.dumps(msg)}])
        self._log_usage(resp)
        call = next((b for b in resp.content if getattr(b, "type", "") == "tool_use"), None)
        if call is None:
            return None
        a = call.input
        try:
            patched = apply_unified_diff(files, a["unified_diff"])
        except (ValueError, KeyError) as e:
            return Candidate(str(a.get("fix_id", "claude")), str(a.get("title", "")), f"patch rejected: {e}",
                             files, "", proposer="claude")
        c = Candidate(str(a["fix_id"]), str(a["title"]), str(a["rationale"]), patched,
                      unified_diff(files, patched), proposer="claude")
        return None if c.key in tried else c

    def _log_usage(self, resp) -> None:
        u = getattr(resp, "usage", None)
        if u is None:
            return
        self.cost_log.parent.mkdir(parents=True, exist_ok=True)
        with open(self.cost_log, "a", encoding="utf-8") as f:
            f.write(json.dumps({"t": _now(), "model": self.model,
                                "input_tokens": getattr(u, "input_tokens", None),
                                "output_tokens": getattr(u, "output_tokens", None)}) + "\n")


# ---- runners -----------------------------------------------------------------------
@dataclass
class Build:
    ok: bool
    log: str
    artifact: str | None = None
    seconds: float = 0.0


@dataclass
class Run:
    ok: bool
    trace: str
    output: str
    log: str = ""
    seconds: float = 0.0


class QemuRunner:
    """The QNX 8.0 x86_64 QEMU target of this repository (scripts/run-qemu-docker.sh).

    build: qcc -Vgcc_ntox86_64 in the SDP container (scripts/qnx-env.sh)
    run:   serial console -> the target fetches the binary with curl from a file drop inside the
           QEMU container (scripts/xfer-server.py, 10.0.2.2:8088), runs it under tracelogger, prints the
           trace with traceprinter filtered to the program's pid and PUTs it back.
    """
    live = True
    container = "qnx-target"

    def __init__(self, img_dir: str | Path | None = None, console: str = "127.0.0.1:4444",
                 seconds: float = 1.5, record: str | Path | None = None):
        self.img = Path(img_dir or os.environ.get("QNX_IMG_DIR") or REPO / "vm" / "img").resolve()
        self.xfer = self.img / "xfer"
        self.console = console
        self.seconds = seconds
        self.record = Path(record) if record else None
        self.label = "QNX 8.0.0 x86_64 in QEMU (TCG), live: qcc build + tracelogger on the target"
        self._uname = None

    # -- availability
    @staticmethod
    def _env() -> dict:
        env = dict(os.environ)
        sock = Path.home() / ".colima" / "default" / "docker.sock"
        if not env.get("DOCKER_HOST") and sock.exists():
            env["DOCKER_HOST"] = f"unix://{sock}"
        return env

    def available(self) -> tuple[bool, str]:
        if not shutil.which("docker"):
            return False, "docker CLI not found"
        sdp = Path(os.environ.get("QNX_SDP", Path.home() / "qnx800"))
        if not (sdp / "qnxsdp-env.sh").exists():
            return False, f"QNX SDP 8.0 not found at {sdp}"
        try:
            r = subprocess.run(["docker", "inspect", "-f", "{{.State.Running}}", self.container],
                               capture_output=True, text=True, timeout=20, env=self._env())
        except (OSError, subprocess.TimeoutExpired) as e:
            return False, f"docker: {e}"
        if r.stdout.strip() != "true":
            return False, "QEMU target container 'qnx-target' is not running (IMG_DIR=vm/img scripts/run-qemu-docker.sh)"
        host, port = self.console.split(":")
        try:
            socket.create_connection((host, int(port)), timeout=3).close()
        except OSError as e:
            return False, f"serial console {self.console}: {e}"
        return True, "ok"

    # -- build
    def build(self, files: dict, name: str) -> Build:
        t0 = time.monotonic()
        work = REPO / ".cache" / "fixer" / name
        if work.exists():
            shutil.rmtree(work)
        (work / "src").mkdir(parents=True)
        for rel, text in files.items():
            p = work / "src" / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")
        srcs = [f"/work/{(work / 'src' / rel).relative_to(REPO).as_posix()}" for rel in files if rel.endswith(".c")]
        out = f"/work/{(work / name).relative_to(REPO).as_posix()}"
        cmd = ["qcc", "-Vgcc_ntox86_64", "-O2", "-Wall", "-Wextra", "-Wno-unused-parameter",
               "-o", out, *srcs]
        try:
            r = subprocess.run([str(REPO / "scripts" / "qnx-env.sh"), *cmd], capture_output=True, text=True,
                               timeout=600, env=self._env(), cwd=REPO)
            log = "$ " + " ".join(shlex.quote(c) for c in cmd) + "\n" + (r.stdout + r.stderr).strip()
            ok = r.returncode == 0 and (work / name).exists()
        except (OSError, subprocess.TimeoutExpired) as e:
            log, ok = f"build did not run: {e}", False
        if ok:
            self.xfer.mkdir(parents=True, exist_ok=True)
            shutil.copy2(work / name, self.xfer / name)
            log += f"\nbuilt {name}: {(work / name).stat().st_size} bytes, qcc 12.2.0 gcc_ntox86_64 (QNX SDP 8.0)"
        return Build(ok, log, name if ok else None, time.monotonic() - t0)

    # -- run
    def _ensure_drop(self) -> None:
        self.xfer.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO / "scripts" / "xfer-server.py", self.xfer / "xfer-server.py")
        (self.xfer / "fx.sh").write_text(_TARGET_SCRIPT, encoding="utf-8")
        env = self._env()
        r = subprocess.run(["docker", "exec", self.container, "sh", "-c", "pgrep -f xfer-server.py >/dev/null"],
                           env=env, capture_output=True)
        if r.returncode != 0:
            subprocess.run(["docker", "exec", "-d", self.container, "python3", "/img/xfer/xfer-server.py",
                            "/img/xfer", "8088"], env=env, check=True, capture_output=True)
            time.sleep(1.0)

    def _console(self, cmd: str, marker: str, timeout: float) -> str:
        host, port = self.console.split(":")
        s = socket.create_connection((host, int(port)), timeout=5)
        s.settimeout(0.3)
        out = b""
        try:
            s.sendall(b"\r")
            end = time.time() + 2
            while time.time() < end:
                try:
                    s.recv(65536)
                except socket.timeout:
                    pass
            s.sendall((cmd + "\r").encode())
            end = time.time() + timeout
            pat = re.compile(re.escape(marker).encode() + rb" [^\r\n]+\r?\n")
            while time.time() < end:
                try:
                    d = s.recv(65536)
                    if d:
                        out += d
                        if pat.search(out):
                            break
                except socket.timeout:
                    pass
        finally:
            s.close()
        return out.decode(errors="replace").replace("\r", "")

    def uname(self) -> str:
        if self._uname is None:
            txt = self._console("uname -a; echo @@UNAME@@'' done", "@@UNAME@@", 20)
            m = re.search(r"^(QNX .*)$", txt, re.M)
            self._uname = m[1].strip() if m else ""
        return self._uname

    def run(self, artifact: str, tag: str) -> Run:
        t0 = time.monotonic()
        self._ensure_drop()
        for ext in (".txt", ".out"):
            (self.xfer / f"{tag}{ext}").unlink(missing_ok=True)
        secs = f"{self.seconds:g}"
        cmd = (f"curl -s -o /tmp/fx.sh http://10.0.2.2:8088/fx.sh && sh /tmp/fx.sh {shlex.quote(artifact)} "
               f"{shlex.quote(tag)} {secs}")
        log = self._console(cmd, "@@FIXDONE@@", timeout=180 + 4 * self.seconds)
        trace_p, out_p = self.xfer / f"{tag}.txt", self.xfer / f"{tag}.out"
        ok = f"@@FIXDONE@@ {tag} ok" in log and trace_p.exists()
        trace = trace_p.read_text(encoding="utf-8", errors="replace") if trace_p.exists() else ""
        output = out_p.read_text(encoding="utf-8", errors="replace") if out_p.exists() else ""
        return Run(ok, trace, output, log[-4000:], time.monotonic() - t0)


# Runs on the QNX target (ksh). $1 = binary name in the drop, $2 = tag, $3 = seconds.
_TARGET_SCRIPT = r"""B=$1; TAG=$2; S=$3
curl -sf -o /tmp/$TAG.bin http://10.0.2.2:8088/$B || { echo "@@FIXDONE@@ $TAG fetch-failed"; exit 1; }
chmod +x /tmp/$TAG.bin
TS=$(( ${S%.*} + 1 ))
tracelogger -w -F1 -F2 -s $TS -f /dev/shmem/$TAG.kev >/dev/null 2>&1 & T=$!
sleep 0.3
/tmp/$TAG.bin $S > /tmp/$TAG.out 2>&1 & P=$!
( sleep 60; kill -9 $P 2>/dev/null ) & W=$!
wait $P; RC=$?
kill $W 2>/dev/null
wait $T
echo "# exit $RC pid $P" >> /tmp/$TAG.out
traceprinter -p '%t CPU:%02C %Z:%z' -f /dev/shmem/$TAG.kev | grep -E "pid:$P( |\$)" > /tmp/$TAG.txt
curl -s -T /tmp/$TAG.txt http://10.0.2.2:8088/$TAG.txt
curl -s -T /tmp/$TAG.out http://10.0.2.2:8088/$TAG.out
rm -f /dev/shmem/$TAG.kev /tmp/$TAG.bin /tmp/$TAG.txt /tmp/$TAG.out
echo "@@FIXDONE@@ $TAG ok"
"""


class ReplayRunner:
    """Re-uses what a live QemuRunner recorded for byte-identical sources (index.json, sha256 keyed).

    No QNX needed. Anything the recording does not cover is reported as unverified, never invented."""
    live = False

    def __init__(self, directory: str | Path):
        self.dir = Path(directory)
        idx = self.dir / "index.json"
        self.index = json.loads(idx.read_text(encoding="utf-8")) if idx.exists() else {"runs": {}}
        self.label = ("REPLAY of a recorded live run on QNX 8.0 (QEMU TCG): build log, program output and kernel "
                      "trace are the recorded ones for the same source sha256; nothing is executed now")
        self._pending: dict = {}

    def available(self) -> tuple[bool, str]:
        return (bool(self.index["runs"]), "ok" if self.index["runs"] else f"no recording in {self.dir}")

    def uname(self) -> str:
        return self.index.get("uname", "")

    def build(self, files: dict, name: str) -> Build:
        rec = self.index["runs"].get(source_hash(files))
        if rec is None:
            return Build(False, "not in the recording: this exact source was never built on the target "
                                "(a live QNX target is needed to verify it)", None)
        self._pending[name] = rec
        return Build(rec["build_ok"], rec["build_log"], name if rec["build_ok"] else None, 0.0)

    def run(self, artifact: str, tag: str) -> Run:
        rec = self._pending.get(artifact)
        if rec is None:
            return Run(False, "", "", "no recorded run")
        trace = (self.dir / rec["trace"]).read_text(encoding="utf-8")
        return Run(True, trace, rec.get("output", ""), "replayed " + rec["trace"], 0.0)


def _record(runner, files: dict, b: Build, r: Run | None, name: str) -> None:
    """Store a live attempt so ReplayRunner can re-check it later without QNX."""
    d = getattr(runner, "record", None)
    if not d or r is None or not r.trace:
        return
    d.mkdir(parents=True, exist_ok=True)
    idx_p = d / "index.json"
    idx = json.loads(idx_p.read_text(encoding="utf-8")) if idx_p.exists() else {"runs": {}}
    if hasattr(runner, "uname"):
        idx["uname"] = runner.uname() or idx.get("uname", "")
    h = source_hash(files)
    tf = f"trace-{h[:12]}.txt"
    head = (f"# pulseviz fix, {name}: kernel trace captured on {getattr(runner, '_uname', None) or 'the QNX target'}, {_now()}\n"
            f"# source sha256 {h}; built with qcc -Vgcc_ntox86_64, run for {getattr(runner, 'seconds', '?')} s\n"
            "# tracelogger -w -F1 -F2 -s N -f /dev/shmem/<tag>.kev ; traceprinter -p '%t CPU:%02C %Z:%z' | grep 'pid:<program pid>'\n"
            "# Lines below are unedited traceprinter output, filtered to the program's process.\n")
    (d / tf).write_text(head + r.trace, encoding="utf-8")
    idx["runs"][h] = {"name": name, "build_ok": b.ok, "build_log": b.log, "trace": tf,
                      "output": r.output, "recorded": _now()}
    idx_p.write_text(json.dumps(idx, indent=1) + "\n", encoding="utf-8")


# ---- the loop -------------------------------------------------------------------------
def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _summary(res: dict, output: str = "") -> dict:
    keep = ("events", "threads", "exchanges", "mutex_waits", "inversions", "total_inversion_us",
            "worst_inversion_us", "unprotected_exchanges", "unprotected_mutex_waits", "span_us")
    s = {k: res.get(k) for k in keep}
    s["episodes"] = res.get("episodes", [])
    s["timeline"] = res.get("timeline")
    s["result"] = parse_result(output)
    s["output"] = output.strip()[-1500:]
    return s


def _stamp(before: dict, after: dict) -> dict:
    """Headline numbers for the UI: episodes and the program's own p99 (TCG: read the ratio)."""
    st = {"inversions_before": before.get("inversions"), "inversions_after": after.get("inversions")}
    b, a = before.get("result") or {}, after.get("result") or {}
    for k in ("p99_ns", "max_ns", "p50_ns"):
        if b.get(k) and a.get(k):
            st[k] = [b[k], a[k], round(b[k] / max(a[k], 1), 1)]
    if b.get("metric"):
        st["metric"] = b["metric"]
    return st


def run_fix(src: str | Path, runner=None, proposer=None, trace_text: str | None = None,
            max_attempts: int = MAX_ATTEMPTS, log=print, tag: str | None = None) -> dict:
    """The closed loop. Returns the JSON report (see the module docstring)."""
    t_start = time.monotonic()
    proposer = proposer or CatalogProposer()
    files0 = load_sources(src)
    name = Path(src).name if Path(src).is_dir() else Path(src).stem
    tag = tag or f"fx-{name}-{datetime.now().strftime('%H%M%S')}"
    try:
        src_disp = Path(src).resolve().relative_to(REPO).as_posix()
    except ValueError:
        src_disp = str(src)
    report = {"tool": "pulseviz fix", "created": _now(), "program": name, "src": src_disp,
              "proposer": {"kind": proposer.kind, "label": proposer.label},
              "target": {"label": runner.label if runner else "none: diagnosis and proposal only, NOT verified",
                         "live": bool(runner and runner.live), "replay": isinstance(runner, ReplayRunner),
                         "uname": (runner.uname() if runner else "")},
              "max_attempts": max_attempts, "source_sha256": source_hash(files0), "attempts": []}

    # 0. the "before" trace: given, or captured from the unpatched program
    if trace_text is None:
        if runner is None:
            raise ValueError("no trace given and no target to capture one")
        log(f"[0] build + trace the unpatched program on {runner.label.split(':')[0]}")
        b = runner.build(files0, f"{tag}-0")
        if not b.ok:
            report.update(status="error", message="the unpatched program does not build", build_log=b.log)
            return report
        r = runner.run(b.artifact, f"{tag}-0")
        _record(runner, files0, b, r, f"{tag}-0")
        if not r.ok:
            report.update(status="error", message="capturing the baseline trace failed", run_log=r.log)
            return report
        trace_text, out0, captured = r.trace, r.output, True
        report["baseline_build"] = {"ok": True, "log": b.log, "seconds": round(b.seconds, 1)}
    else:
        out0, captured = "", False
    res0 = inv.analyze(trace_text, timeline=True)
    before = _summary(res0, out0)
    report["before"] = before
    log(f"[0] before: {res0['inversions']} inversion episode(s) in {inv._waits(res0)}"
        + (f"; program: {before['result']}" if before["result"] else ""))
    if not res0["inversions"] and captured and not before["result"]:
        # round 6: a program that failed (here: open() before its own resource manager could answer) shows no
        # inversion because it never ran its loop; that is not "clean"
        report.update(status="error", message="the unpatched program printed no RESULT line (it failed or hung): "
                      "nothing was judged", output=out0[-1500:])
        log("[0] the unpatched program printed no RESULT line: nothing judged")
        return report
    if not res0["inversions"]:
        report.update(status="clean", message="the trace holds no priority inversion: nothing to fix")
        return report

    cur_files, cur_res, cur_sum = files0, res0, before
    tried: set = set()
    final = None
    for n in range(1, max_attempts + 1):
        ev = evidence(cur_res)
        cand = proposer.propose(ev, cur_files, tried, report["attempts"])
        if cand is None:
            report["attempts"].append({"n": n, "verdict": "no-candidate", "evidence": ev,
                                       "notes": source_notes(cur_files, ev),
                                       "message": "no catalog fix matches this evidence and source"})
            log(f"[{n}] no further candidate for this evidence")
            break
        tried.add(cand.key)
        att = {"n": n, "fix_id": cand.fix_id, "title": cand.title, "rationale": cand.rationale,
               "proposer": cand.proposer, "where": cand.where, "diff": cand.diff, "evidence": ev,
               "notes": source_notes(cur_files, ev), "source_sha256": source_hash(cand.files)}
        report["attempts"].append(att)
        log(f"[{n}] {cand.proposer}: {cand.title}")
        if not cand.diff:
            att.update(verdict="rejected", build_ok=False, message=cand.rationale)
            continue
        if runner is None:
            att.update(verdict="unverified", build_ok=None,
                       message="no target: the patch was neither built nor run")
            break
        b = runner.build(cand.files, f"{tag}-{n}")
        att["build"] = {"ok": b.ok, "log": b.log[-3000:], "seconds": round(b.seconds, 1)}
        att["build_ok"] = b.ok
        if not b.ok:
            att.update(verdict="build-failed" if runner.live or "not in the recording" not in b.log else "unverified",
                       kept=False)
            log(f"[{n}] build failed: patch reverted")
            continue
        r = runner.run(b.artifact, f"{tag}-{n}")
        _record(runner, cand.files, b, r, f"{tag}-{n}")
        att["run"] = {"ok": r.ok, "seconds": round(r.seconds, 1), "log": r.log[-1500:]}
        if not r.ok or not r.trace.strip():
            att.update(verdict="run-failed", kept=False)
            log(f"[{n}] run/trace failed: patch reverted")
            continue
        try:
            res = inv.analyze(r.trace, timeline=True)
        except inv.TraceError as e:
            att.update(verdict="run-failed", kept=False, message=str(e))
            continue
        ok, lines = inv.gate(dict(res, trace=f"attempt {n} trace"), 0)
        after = _summary(res, r.output)
        judged = (res["exchanges"] - res["unresolved_exchanges"]
                  + res.get("mutex_waits", 0) - res.get("unresolved_mutex_waits", 0))
        if ok and (judged < 1 or not after["result"]):
            # 0 episodes proves nothing if the program did not finish or no wait between its own threads was seen
            ok = False
            lines = [f"FAIL attempt {n} trace: 0 episodes but " + ("the program printed no RESULT line (crash or hang?)"
                     if not after["result"] else "no MsgSend or mutex wait between the program's own threads to judge")]
        att.update(after=after, gate=lines, gate_ok=ok, inversions_after=res["inversions"])
        if ok:
            att.update(verdict="pass", kept=True)
            cur_files, cur_res, cur_sum = cand.files, res, after
            final = after
            log(f"[{n}] gate PASS: {lines[0]}")
            break
        t_before, t_after = _count(cur_res, cand.kind), _count(res, cand.kind)
        att["targeted"] = {"kind": cand.kind or "all", "before": t_before, "after": t_after}
        if t_after < t_before:
            att.update(verdict="improved", kept=True)
            other = res["inversions"] - t_after
            att["message"] = (f"{cand.kind or 'all'} episodes {t_before} -> {t_after}"
                              + (f"; {other} episode(s) of another kind now visible: planning again from the new trace"
                                 if other else ""))
            log(f"[{n}] {att['message']}: patch kept")
            cur_files, cur_res, cur_sum = cand.files, res, after
        else:
            att.update(verdict="no-improvement", kept=False)
            log(f"[{n}] no improvement: patch reverted")

    for a in report["attempts"]:
        if a.get("after") and a["after"] is not final and a["after"] is not cur_sum:
            a["after"].pop("timeline", None)
    report["final"] = {"diff": unified_diff(files0, cur_files), "source_sha256": source_hash(cur_files),
                       "files": {k: v for k, v in cur_files.items() if v != files0.get(k)}}
    if final is not None:
        report["status"] = "fixed"
        report["final"].update(stamp=_stamp(before, final), after=final)
    elif any(a.get("verdict") == "unverified" for a in report["attempts"]):
        report["status"] = "unverified"
    else:
        report["status"] = "not-fixed"
        report["final"]["after"] = cur_sum
    report["attempts_used"] = sum(1 for a in report["attempts"] if a.get("diff"))
    report["seconds"] = round(time.monotonic() - t_start, 1)
    return report


def _count(res: dict, kind: str | None) -> int:
    """Episodes of the kind a fix targets. A fix is kept when it removes what it was meant to remove,
    even if that exposes a second hop of another kind (which the next attempt then targets)."""
    if kind is None:
        return res["inversions"]
    return sum(1 for e in res.get("episodes", []) if e.get("kind", "message") == kind)


def format_report(rep: dict) -> str:
    out = [f"pulseviz fix: {rep['program']} ({rep['src']})",
           f"  proposer: {rep['proposer']['label']}",
           f"  target:   {rep['target']['label']}" + (f"  [{rep['target']['uname']}]" if rep['target'].get('uname') else "")]
    b = rep.get("before")
    if b:
        out.append(f"  before:   {b['inversions']} inversion episode(s), worst {inv.fmt_us(b['worst_inversion_us'] or 0)}"
                   + _res_txt(b))
    prev_max = ((b or {}).get("result") or {}).get("max_ns")
    for a in rep.get("attempts", []):
        verdict = "IMPROVED (gate FAIL, patch kept)" if a["verdict"] == "improved" else a["verdict"].upper()
        head = f"  attempt {a['n']}: {a.get('title', '')} [{a.get('proposer', '')}] -> {verdict}"
        out.append(head)
        a_max = (((a.get("after") or {}).get("result")) or {}).get("max_ns")
        if a.get("gate"):
            out.append("      " + a["gate"][0] + _res_txt(a.get("after") or {}))
        if a.get("message"):
            out.append("      " + a["message"])
        if a.get("verdict") == "unverified" and a.get("diff"):
            out.append("      proposed patch (NOT built, NOT measured):")
            out += ["        " + l for l in a["diff"].splitlines()]
        for n in a.get("notes", []):
            out.append("      note: " + n)
        if a["verdict"] == "improved" and a_max and prev_max and a_max > prev_max:
            out.append(f"      note: max rose {_ns(prev_max)} -> {_ns(a_max)}: one sample of "
                       f"{(a['after'].get('result') or {}).get('n', '?')}, measured while the remaining inversions were still "
                       "in the program, under TCG emulation; the gate judges the kernel trace, not the max")
        if a_max:
            prev_max = a_max
    st = rep.get("status")
    if st == "fixed":
        s = rep["final"]["stamp"]
        line = f"  FIXED: {s['inversions_before']} -> {s['inversions_after']} inversion episodes"
        for k in ("p99_ns", "max_ns"):
            if s.get(k):
                line += f"; program {k[:-3]} {_ns(s[k][0])} -> {_ns(s[k][1])} ({s[k][2]}x)"
        out.append(line)
        out.append("  final patch:\n" + "\n".join("    " + l for l in rep["final"]["diff"].splitlines()))
    else:
        out.append(f"  {str(st).upper()}" + (f": {rep['message']}" if rep.get("message") else ""))
    if not rep["target"]["live"]:
        out.append("  note: " + ("REPLAY, not a new measurement" if rep["target"]["replay"]
                                 else "no target: nothing was built or measured"))
    return "\n".join(out)


def _ns(ns: int) -> str:
    return inv.fmt_us(ns / 1000)


def _res_txt(s: dict) -> str:
    r = s.get("result") or {}
    if not r.get("p99_ns"):
        return ""
    return f"; program {r.get('metric', '')} p50 {_ns(r['p50_ns'])}, p99 {_ns(r['p99_ns'])}, max {_ns(r['max_ns'])}"


def make_runner(spec: str, src: str | Path, seconds: float, record: str | None):
    """auto | qemu | replay[:DIR] | none."""
    name = Path(src).name
    default_replay = REPO / "docs" / "evidence" / "fix" / name
    if spec in ("none", ""):
        return None, "no target"
    if spec.startswith("replay"):
        d = spec.partition(":")[2] or default_replay
        rr = ReplayRunner(d)
        ok, why = rr.available()
        return (rr if ok else None), why
    q = QemuRunner(seconds=seconds, record=record)
    ok, why = q.available()
    if ok:
        return q, "ok"
    if spec == "qemu":
        return None, why
    rr = ReplayRunner(default_replay)                       # auto: fall back to the recording
    return (rr, f"live target unavailable ({why}); using the recording") if rr.available()[0] else (None, why)
