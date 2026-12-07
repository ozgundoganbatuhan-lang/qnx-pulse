"""Priority-inversion detector for QNX kernel traces.

Works on any `tracelogger` capture printed with `traceprinter`, not only on a
qnx-pulse run:

  tracelogger -w -F1 -F2 -s 2 -f /dev/shmem/my.kev            # target
  traceprinter -p "%t CPU:%02C %Z:%z" -f /dev/shmem/my.kev > my-trace.txt
  python3 -m pulseviz inversions my-trace.txt                 # host

What counts as an inversion episode: a client thread is blocked in MsgSend()
(SEND- or REPLY-blocked), the server thread that serves it is READY at a
priority below the client's, and a third thread whose priority lies between
the two is RUNNING. The episode's `inversion_us` is the time for which all
three conditions held.

How threads are identified, since COMM events carry no sender tid:
  - the client is the thread that was RUNNING on the CPU that logged SND_MESSAGE
    (fallback: the thread that enters THSEND / THREPLY);
  - the server is the thread RUNNING on the CPU that logged the matching
    REPLY_MESSAGE (fallback: the one that logged REC_MESSAGE for the rcvid).

Mutexes (kind "mutex"): a thread blocked in THMUTEX is the waiter; the lock
holder is the thread RUNNING on the CPU that logs the waiter's wake-up (the
unlock happens there). The same three conditions are then replayed for the
wait: holder READY below the waiter's priority while a thread in between runs.
With PTHREAD_PRIO_INHERIT (the QNX default) the kernel boosts the holder and the
trace shows it at the waiter's priority, so there is no episode.

Limits: thread state events must be in the trace (do not filter out the THREAD
class). When a dump is filtered to one process, CPU time taken by other
processes is invisible; it is reported as `unseen_us` and never counted as an
inversion. Waits on condvars, semaphores and other sync objects are not judged.
"""
from __future__ import annotations

import re
from bisect import bisect_right
from dataclasses import dataclass, field
from statistics import median

STATES = {
    "THDEAD", "THRUNNING", "THREADY", "THSTOPPED", "THSEND", "THRECEIVE", "THREPLY", "THSTACK",
    "THWAITTHREAD", "THWAITPAGE", "THSIGSUSPEND", "THSIGWAITINFO", "THNANOSLEEP", "THMUTEX",
    "THCONDVAR", "THJOIN", "THINTR", "THSEM", "THWAITCTX", "THNET_SEND", "THNET_REPLY",
}
BLOCKED_ON_SERVER = ("THSEND", "THREPLY")
BLOCKED_ON_MUTEX = ("THMUTEX",)
OPEN_REPLAY_BUDGET = 2_000_000     # events replayed for exchanges still open at the end of the trace
MAX_TIMELINE_SEGS = 20_000

_T_HUMAN = re.compile(r"^\s*(\d+)\.(\d+)\.(\d+)us\s+")
_T_CYCLES = re.compile(r"^\s*t:0x([0-9a-fA-F]+)\s+")
_EVENT = re.compile(r"CPU:(\d+)\s+([A-Z_]+)\s*:\s*([A-Z_0-9]+)\s*(.*)$")
_FIELD = re.compile(r"([A-Za-z_]+(?:\([a-z]+\))?):\s*(\S+)")
_CPS = re.compile(r"TRACE_CYCLES_PER_SEC::\s*(\d+)")


class TraceError(ValueError):
    """The text is not a usable traceprinter dump."""


def _num(s: str | None) -> int | None:
    if s is None:
        return None
    try:
        return int(s.rstrip(","), 0)
    except ValueError:
        return None


@dataclass
class _Block:
    """One MsgSend() in flight: the client is (about to be) blocked on a server."""
    client: tuple
    cprio: int
    t0: float
    i0: int                       # index into the thread-event list at the send
    running: dict                 # cpu -> (thread key, priority) at the send
    rcvid: int | None
    blocked: bool                 # False until the client's THSEND/THREPLY is seen
    server: tuple | None = None
    kind: str = "message"         # "message" (MsgSend) or "mutex" (pthread_mutex_lock)

    @property
    def wait_states(self) -> tuple:
        return BLOCKED_ON_MUTEX if self.kind == "mutex" else BLOCKED_ON_SERVER


@dataclass
class _Thread:
    state: str = ""
    prio: int | None = None
    hist: list = field(default_factory=list)      # (event index, state, priority)
    idx: list = field(default_factory=list)       # event indices, for bisect
    pmin: int | None = None
    pmax: int | None = None
    created: bool = False                         # the trace saw THCREATE: its whole history is in the dump


def _label(key: tuple, names: dict) -> str:
    n = names.get(key[0])
    return f"{n} pid {key[0]} tid {key[1]}" if n else f"pid {key[0]} tid {key[1]}"


def fmt_us(us: float) -> str:
    return f"{us:.0f} us" if us < 1000 else f"{us / 1000:.2f} ms"


def fmt_t(us: float) -> str:
    """Same layout as traceprinter %t: seconds.milliseconds.microseconds."""
    u = int(round(us))
    return f"{u // 1_000_000}.{u // 1000 % 1000:03d}.{u % 1000:03d}us"


class _Analyzer:
    def __init__(self, min_us: float, cycles_per_sec: int | None):
        self.min_us = min_us
        self.cps = cycles_per_sec
        self.ev: list = []            # (t_us, cpu, key, state, prio): thread state changes only
        self.th: dict = {}
        self.running: dict = {}       # cpu -> key
        self.cpu_of: dict = {}        # key -> cpu
        self.blocks: dict = {}        # client key -> _Block
        self.mblocks: dict = {}       # mutex waiter key -> _Block
        self.mutex_waits = 0
        self.mutex_unprotected = 0
        self.mutex_unresolved = 0
        self.mutex_wait_times: list = []
        self.rcvid_server: dict = {}
        self.names: dict = {}
        self.episodes: list = []
        self.exchanges = 0
        self.unprotected = 0
        self.unresolved = 0
        self.blocked_times: list = []
        self.skipped = 0
        self.events = 0
        self.fmt = None
        self.t_first = None
        self.t_last = 0.0
        self._msb = None
        self._prev_cycles = None
        self._wraps = 0
        self._cycle_base = None

    # ---- parsing -------------------------------------------------------
    def _time(self, line: str):
        m = _T_HUMAN.match(line)
        if m:
            self.fmt = self.fmt or "traceprinter %t (s.ms.us)"
            return int(m[1]) * 1_000_000 + int(m[2]) * 1000 + int(m[3])
        m = _T_CYCLES.match(line)
        if not m:
            return None
        self.fmt = self.fmt or "traceprinter default (clock cycles)"
        if not self.cps:
            raise TraceError("timestamps are raw clock cycles and the dump has no TRACE_CYCLES_PER_SEC "
                             "header: pass --cycles-per-sec N, or print the trace with "
                             "traceprinter -p '%t CPU:%02C %Z:%z'")
        lsb = int(m[1], 16)
        if self._msb is not None:
            cyc = (self._msb << 32) | lsb
            if self._prev_cycles is not None and cyc < self._prev_cycles:    # lsb wrapped before the next TIME event
                cyc += 1 << 32
        else:
            if self._prev_cycles is not None and lsb + (self._wraps << 32) < self._prev_cycles:
                self._wraps += 1
            cyc = lsb + (self._wraps << 32)
        self._prev_cycles = cyc
        if self._cycle_base is None:
            self._cycle_base = cyc
        return (cyc - self._cycle_base) * 1e6 / self.cps

    def feed(self, line: str) -> None:
        if not line.strip() or line.lstrip().startswith("#"):
            return
        if self.cps is None:
            m = _CPS.search(line)
            if m:
                self.cps = int(m[1])
                return
        m = _EVENT.search(line)
        if not m:
            self.skipped += 1
            return
        cls, name = m[2], m[3]
        f = {k.split("(")[0]: v for k, v in _FIELD.findall(m[4])}
        if cls == "CONTROL":
            if name == "TIME" and _num(f.get("msb")) is not None:
                self._msb = _num(f["msb"])
            return
        t = self._time(line)
        if t is None:
            self.skipped += 1
            return
        cpu = int(m[1])
        self.events += 1
        if self.t_first is None:
            self.t_first = t
        self.t_last = max(self.t_last, t)
        pid, tid = _num(f.get("pid")), _num(f.get("tid"))
        if cls == "THREAD":
            if pid is None or tid is None:
                return
            if name in STATES:
                self._thread_state(t, cpu, (pid, tid), name, _num(f.get("priority")))
            elif name == "THDESTROY":
                self._thread_state(t, cpu, (pid, tid), "THDEAD", None)
            elif name == "THCREATE":
                self.th.setdefault((pid, tid), _Thread()).created = True
        elif cls == "PROCESS":
            if pid is not None and "name" in f and name.endswith("_NAME"):
                self.names[pid] = f["name"].rsplit("/", 1)[-1]
        elif cls == "COMM":
            if name == "SND_MESSAGE":
                self._send(t, cpu, _num(f.get("rcvid")))
            elif name == "REC_MESSAGE":
                self._receive(cpu, _num(f.get("rcvid")))
            elif name in ("REPLY_MESSAGE", "MSG_ERROR", "ERROR"):
                if pid is not None and tid is not None:
                    self._reply(t, cpu, (pid, tid))

    # ---- state tracking --------------------------------------------------
    def _thread_state(self, t, cpu, key, state, prio) -> None:
        th = self.th.get(key)
        if th is None:
            th = self.th[key] = _Thread()
        if prio is None:
            prio = th.prio
        holder = self.running.get(cpu)            # before this event: who ran on the CPU that logged it
        i = len(self.ev)
        self.ev.append((t, cpu, key, state, prio))
        th.hist.append((i, state, prio))
        th.idx.append(i)
        was_blocked = th.state in BLOCKED_ON_SERVER
        th.state, th.prio = state, prio
        if prio is not None:
            th.pmin = prio if th.pmin is None else min(th.pmin, prio)
            th.pmax = prio if th.pmax is None else max(th.pmax, prio)
        old = self.cpu_of.pop(key, None)
        if old is not None and self.running.get(old) == key:
            del self.running[old]
        if state == "THRUNNING":
            prev = self.running.get(cpu)
            if prev is not None:
                self.cpu_of.pop(prev, None)
            self.running[cpu] = key
            self.cpu_of[key] = cpu
        b = self.blocks.get(key)
        if state in BLOCKED_ON_SERVER:
            if b is None:
                if prio is not None:
                    self.blocks[key] = _Block(key, prio, t, i, self._snapshot(), None, True)
            else:
                b.blocked = True
        elif b is not None and b.blocked and was_blocked:
            # the client left SEND/REPLY without a REPLY_MESSAGE (timeout, signal, pulse unblock)
            self._close(self.blocks.pop(key), t, i, None, False)
        mb = self.mblocks.get(key)
        if state in BLOCKED_ON_MUTEX:
            if mb is None and prio is not None:
                self.mblocks[key] = _Block(key, prio, t, i, self._snapshot(), None, True, kind="mutex")
        elif mb is not None:
            # the waiter got the lock: the unlocking thread (the holder) was running on this CPU
            self._close(self.mblocks.pop(key), t, i, holder if holder != key else None, False)

    def _snapshot(self) -> dict:
        return {c: (k, self.th[k].prio) for c, k in self.running.items()}

    def _send(self, t, cpu, rcvid) -> None:
        key = self.running.get(cpu)
        if key is None or self.th[key].prio is None:
            return                         # sender unknown: the THSEND/THREPLY fallback will open the block
        self.blocks[key] = _Block(key, self.th[key].prio, t, len(self.ev), self._snapshot(), rcvid, False)

    def _receive(self, cpu, rcvid) -> None:
        srv = self.running.get(cpu)
        if srv is None:
            return
        if rcvid is not None:
            self.rcvid_server[rcvid] = srv
        for b in self.blocks.values():     # dict order = send order: the oldest unserved send gets it
            if b.server is None and b.client != srv and (b.rcvid == rcvid or b.rcvid is None):
                b.server = srv
                break

    def _reply(self, t, cpu, client) -> None:
        b = self.blocks.pop(client, None)
        if b is not None:
            self._close(b, t, len(self.ev), self.running.get(cpu), False)

    # ---- one exchange ----------------------------------------------------
    def _close(self, b: _Block, t1, i1, server, still_open: bool) -> None:
        if server is None or server == b.client:
            server = b.server or self.rcvid_server.get(b.rcvid)
        mutex = b.kind == "mutex"
        if not still_open:
            if mutex:
                self.mutex_waits += 1
                self.mutex_wait_times.append(t1 - b.t0)
            else:
                self.exchanges += 1
                self.blocked_times.append(t1 - b.t0)
        if server is None or server == b.client or server not in self.th:
            if not still_open:
                if mutex:
                    self.mutex_unresolved += 1
                else:
                    self.unresolved += 1
            return
        th = self.th[server]
        k = bisect_right(th.idx, b.i0 - 1)             # first server event inside the window
        s_state, s_prio = (th.hist[k - 1][1], th.hist[k - 1][2]) if k else ("", None)
        inside = [h for h in th.hist[k:] if h[0] < i1]
        prios = [p for p in [s_prio] + [h[2] for h in inside] if p is not None]
        if not prios or min(prios) >= b.cprio:
            return                                     # the server never ran below the client: nothing to replay
        if still_open:
            if i1 - b.i0 > self._open_budget:
                self.open_skipped += 1
                return
            self._open_budget -= i1 - b.i0

        run = dict(b.running)
        waits = b.wait_states
        blocked = b.blocked and b.i0 < len(self.ev) and self.ev[b.i0][2] == b.client \
            and self.ev[b.i0][3] in waits          # block opened by the fallback: already blocked at t0
        prev_t = b.t0
        wait = inv = unseen = higher = 0.0
        mids: dict = {}
        first_inv = last_inv = None
        low = s_prio if s_prio is not None else min(prios)
        for j in range(b.i0, i1 + 1):
            # multi-CPU dumps are ordered per buffer, not globally: an event of another CPU can carry a
            # timestamp after the reply; clamp so an episode never counts time outside its own window
            t = min(self.ev[j][0], t1) if j < i1 else t1
            dt = t - prev_t
            if dt > 0 and blocked and s_state == "THREADY" and s_prio is not None and s_prio < b.cprio:
                wait += dt
                others = [(k2, p) for (k2, p) in run.values()
                          if k2 != server and k2 != b.client and p is not None]
                mid = [(k2, p) for (k2, p) in others if s_prio < p < b.cprio]
                if mid:
                    inv += dt
                    low = min(low, s_prio)
                    if first_inv is None:
                        first_inv = prev_t
                    last_inv = t
                    for k2, p in mid:
                        m = mids.setdefault(k2, [p, 0.0])
                        m[0] = max(m[0], p)
                        m[1] += dt
                elif any(p >= b.cprio for _, p in others):
                    higher += dt
                else:
                    unseen += dt
            prev_t = max(prev_t, t)
            if j == i1:
                break
            _, cpu, key, state, prio = self.ev[j]
            for c in [c for c, (k2, _) in run.items() if k2 == key]:
                del run[c]
            if state == "THRUNNING":
                run[cpu] = (key, prio)
            if key == server:
                s_state, s_prio = state, prio
            elif key == b.client and state in waits:
                blocked = True

        served_at = s_prio if s_prio is not None else min(prios)
        # QNX boosts a thread for a channel only once the thread is associated with it, i.e. after its first
        # MsgReceive() (sys_arch "Server boost"). True: it had been RECEIVE-blocked before this wait began;
        # False: the trace saw it created and it had never been; None: unknown (created before the dump)
        received = any(h[1] == "THRECEIVE" for h in th.hist[:k])
        received_before = True if received else (False if th.created else None)
        if not still_open and served_at < b.cprio:
            if mutex:
                self.mutex_unprotected += 1
            else:
                self.unprotected += 1
        if inv <= 0 or inv < self.min_us:
            return
        pre = sorted(mids.items(), key=lambda kv: -kv[1][1])
        top = max(p for _, (p, _) in pre)
        who = ", ".join(_label(k2, self.names) for k2, _ in pre[:3])
        base = th.pmin if th.pmin is not None else low
        if mutex:
            raised = f" (raised from {base})" if low > base else ""
            hint = (f"mutex without priority inheritance: holder {_label(server, self.names)} ran at priority {low}{raised} "
                    f"while a priority-{b.cprio} thread waited for the lock (mutex created with PTHREAD_PRIO_NONE?). "
                    f"Use PTHREAD_PRIO_INHERIT, the QNX default, or PTHREAD_PRIO_PROTECT with a ceiling of at least "
                    f"{b.cprio} (preempted by {who}).")
        elif served_at >= b.cprio and received_before is False:
            hint = (f"start-up race: server {_label(server, self.names)} had not yet called MsgReceive() when the "
                    f"priority-{b.cprio} client sent, so QNX could not boost it (a thread is associated with a channel "
                    f"only at its first MsgReceive); it waited READY at priority {low} and reached {served_at} only "
                    "when it received. Make every server thread RECEIVE-blocked before clients start.")
        elif served_at >= b.cprio:
            hint = (f"server {_label(server, self.names)} reached priority {served_at} only after waiting at "
                    f"priority {low}: look for a second hop (the server itself blocked on a lower-priority "
                    "server) or a late priority change.")
        else:
            hint = (f"server channel lacks priority inheritance: {_label(server, self.names)} stayed at priority "
                    f"{low} while serving a priority-{b.cprio} client (channel created with _NTO_CHF_FIXED_PRIORITY?). "
                    f"Remove the flag, or run the server above priority {top} (preempted by {who}).")
        if unseen > inv:
            hint += (f" Another {fmt_us(unseen)} of the wait has no visible CPU owner: the dump looks filtered, "
                     "analyse the unfiltered trace to see who ran.")
        self.episodes.append({
            "kind": b.kind,
            "start_us": round(b.t0, 3), "end_us": round(t1, 3),
            "start": fmt_t(b.t0), "end": fmt_t(t1),
            "blocked_us": round(t1 - b.t0, 3),
            "inversion_us": round(inv, 3),
            "inversion_start_us": round(first_inv, 3), "inversion_end_us": round(last_inv, 3),
            "server_wait_us": round(wait, 3),
            "unseen_us": round(unseen, 3),
            "higher_priority_us": round(higher, 3),
            "open": still_open,
            "client": {"pid": b.client[0], "tid": b.client[1], "priority": b.cprio,
                       "name": self.names.get(b.client[0])},
            "server": {"pid": server[0], "tid": server[1], "priority": low, "base_priority": base,
                       "priority_at_reply": served_at, "peak_priority": max(prios), "received_before": received_before,
                       "name": self.names.get(server[0])},
            "preemptors": [{"pid": k2[0], "tid": k2[1], "priority": p, "ran_us": round(d, 3),
                            "name": self.names.get(k2[0])} for k2, (p, d) in pre],
            "hint": hint,
        })

    # ---- result ----------------------------------------------------------
    def finish(self, timeline: bool) -> dict:
        if not self.ev:
            raise TraceError("no thread state events found: expected traceprinter lines such as "
                             "'0.145.037us CPU:00 THREAD:THREPLY pid:1171458 tid:5 priority:40 policy:1'")
        self._open_budget = OPEN_REPLAY_BUDGET
        self.open_skipped = 0
        still = [b for b in self.blocks.values() if b.blocked]
        for b in still:
            self._close(b, self.t_last, len(self.ev), None, True)
        self.episodes.sort(key=lambda e: e["start_us"])
        for n, e in enumerate(self.episodes, 1):
            e["id"] = n
        inv = [e["inversion_us"] for e in self.episodes]
        bt = self.blocked_times
        out = {
            "format": self.fmt,
            "events": self.events,
            "skipped_lines": self.skipped,
            "span_us": round(self.t_last - (self.t_first or 0), 3),
            "threads": len(self.th),
            "exchanges": self.exchanges,
            "open_exchanges": len(still),
            "open_exchanges_skipped": self.open_skipped,
            "unresolved_exchanges": self.unresolved,
            "unprotected_exchanges": self.unprotected,
            "mutex_waits": self.mutex_waits,
            "open_mutex_waits": len(self.mblocks),
            "unresolved_mutex_waits": self.mutex_unresolved,
            "unprotected_mutex_waits": self.mutex_unprotected,
            "median_mutex_wait_us": round(median(self.mutex_wait_times), 3) if self.mutex_wait_times else None,
            "max_mutex_wait_us": round(max(self.mutex_wait_times), 3) if self.mutex_wait_times else None,
            "median_send_to_reply_us": round(median(bt), 3) if bt else None,
            "max_send_to_reply_us": round(max(bt), 3) if bt else None,
            "inversions": len(self.episodes),
            "total_inversion_us": round(sum(inv), 3),
            "worst_inversion_us": round(max(inv), 3) if inv else 0,
            "min_us": self.min_us,
            "episodes": self.episodes,
        }
        if timeline:
            out["timeline"] = self._timeline()
        return out

    def _timeline(self) -> dict:
        role: dict = {}
        for e in self.episodes:
            for p in e["preemptors"]:
                role[(p["pid"], p["tid"])] = "preemptor"
        for e in self.episodes:
            mutex = e.get("kind") == "mutex"
            role.setdefault((e["server"]["pid"], e["server"]["tid"]), "holder" if mutex else "server")
            role.setdefault((e["client"]["pid"], e["client"]["tid"]), "waiter" if mutex else "client")
            if not mutex:      # a message role wins over a mutex role (two_hop: the server is also a waiter)
                role[(e["server"]["pid"], e["server"]["tid"])] = "server"
                role[(e["client"]["pid"], e["client"]["tid"])] = "client"
        keys = list(self.th) if len(self.th) <= 16 else [k for k in self.th if k in role]
        keys.sort(key=lambda k: (-(self.th[k].pmax or 0), k))
        t_end = self.t_last
        lanes, total, truncated = [], 0, len(keys) < len(self.th)
        for k in keys:
            th, segs = self.th[k], []
            for n, (i, state, prio) in enumerate(th.hist):
                if total >= MAX_TIMELINE_SEGS:
                    truncated = True
                    break
                end = self.ev[th.hist[n + 1][0]][0] if n + 1 < len(th.hist) else t_end
                segs.append([round(self.ev[i][0], 3), round(end, 3), state[2:], prio])
                total += 1
            lanes.append({"pid": k[0], "tid": k[1], "name": self.names.get(k[0]),
                          "priority": [th.pmin, th.pmax], "role": role.get(k, ""), "segs": segs})
        return {"t0_us": round(self.t_first or 0, 3), "t1_us": round(t_end, 3),
                "threads": lanes, "truncated": truncated}


def analyze(text: str, min_us: float = 0.0, cycles_per_sec: int | None = None,
            timeline: bool = False) -> dict:
    """Analyse a traceprinter text dump. Raises TraceError when it has no usable events."""
    a = _Analyzer(min_us, cycles_per_sec)
    for line in text.splitlines():
        a.feed(line)
    return a.finish(timeline)


def analyze_file(path: str, **kw) -> dict:
    import sys
    if path == "-":
        text = sys.stdin.read()
    elif path.endswith(".gz"):                   # large system-wide dumps are stored gzipped
        import gzip
        with gzip.open(path, "rt", encoding="utf-8", errors="replace") as f:
            text = f.read()
    else:
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read()
    res = analyze(text, **kw)
    res["trace"] = path
    return res


def load_pidin_names(path: str) -> dict:
    """pid -> program name from a `pidin -f anp` (or `pidin`) listing captured on the same target.

    Kernel dumps filtered by traceprinter rarely carry process names; a pidin listing taken during or right
    after the trace labels the system services (io-sock, devb-eide, procnto...) in reports."""
    names: dict = {}
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            parts = line.split()
            if len(parts) >= 2 and parts[0].isdigit() and not parts[1].isdigit():
                names.setdefault(int(parts[0]), parts[1].rsplit("/", 1)[-1])
    return names


def apply_names(res: dict, names: dict) -> dict:
    """Fill missing process names in the episodes (client, server, preemptors) from a pid -> name map."""
    for e in res["episodes"]:
        for who in [e["client"], e["server"], *e["preemptors"]]:
            if not who.get("name") and who["pid"] in names:
                who["name"] = names[who["pid"]]
    return res


def _who(d: dict, tid: bool = True) -> str:
    base = f"{d['name']} pid {d['pid']}" if d.get("name") else f"pid {d['pid']}"
    return f"{base} tid {d['tid']}" if tid else base


def summarize(res: dict) -> list[dict]:
    """Group episodes by (kind, client thread, server thread): one line per inversion *pattern*.

    A system-wide trace can hold hundreds of episodes of the same bug; the groups say which code paths are
    involved and which processes preempted them, so the report points at programs instead of timestamps."""
    groups: dict = {}
    for e in res["episodes"]:
        c, s = e["client"], e["server"]
        key = (e.get("kind", "message"), c["pid"], c["tid"], s["pid"], s["tid"])
        g = groups.setdefault(key, {"kind": key[0], "client": dict(c), "server": dict(s), "episodes": 0,
                                    "inversion_us": 0.0, "worst_us": 0.0, "first": e["start"],
                                    "preemptors": {}, "hint": e["hint"].split(" (preempted by")[0]})
        g["episodes"] += 1
        g["inversion_us"] += e["inversion_us"]
        g["worst_us"] = max(g["worst_us"], e["inversion_us"])
        g["server"]["priority"] = min(g["server"]["priority"], s["priority"])
        for p in e["preemptors"]:
            pk = (p["pid"], p.get("name"))
            q = g["preemptors"].setdefault(pk, {"pid": p["pid"], "name": p.get("name"), "priority": p["priority"],
                                                 "episodes": 0, "ran_us": 0.0})
            q["priority"] = max(q["priority"], p["priority"])
            q["episodes"] += 1
            q["ran_us"] += p["ran_us"]
    out = []
    for g in sorted(groups.values(), key=lambda g: -g["inversion_us"]):
        g["preemptors"] = sorted(g["preemptors"].values(), key=lambda q: -q["ran_us"])
        g["inversion_us"] = round(g["inversion_us"], 3)
        for q in g["preemptors"]:
            q["ran_us"] = round(q["ran_us"], 3)
        out.append(g)
    return out


def report_summary(res: dict) -> str:
    """Header of report() + one block per inversion pattern instead of one per episode."""
    head = report({**res, "episodes": []}).splitlines()
    if not res["episodes"]:
        return "\n".join(head)
    head = head[:-1]                                   # drop "no priority inversion found"
    groups = summarize(res)
    procs = {g["client"]["pid"] for g in groups} | {g["server"]["pid"] for g in groups}
    head.append(f"{res['inversions']} priority inversion episode(s), {fmt_us(res['total_inversion_us'])} in total, "
                f"worst {fmt_us(res['worst_inversion_us'])}: {len(groups)} pattern(s) in {len(procs)} process(es)")
    for i, g in enumerate(groups, 1):
        c, s = g["client"], g["server"]
        what = "waits for a mutex held by" if g["kind"] == "mutex" else "blocked on"
        head.append(f"P{i}  {g['episodes']} episode(s), {fmt_us(g['inversion_us'])} inverted, worst {fmt_us(g['worst_us'])}, "
                    f"first at {g['first']}")
        head.append(f"    {_who(c)} prio {c['priority']}  {what}  {_who(s)} prio {s['priority']}")
        pre = ", ".join(f"{_who(q, tid=False)} prio {q['priority']} ({q['episodes']}x, {fmt_us(q['ran_us'])})"
                        for q in g["preemptors"][:5])
        head.append(f"    preempted by: {pre}")
        top = max(q["priority"] for q in g["preemptors"])
        hint = re.sub(r"above priority \d+", f"above priority {top}", g["hint"]).rstrip(". ") + "."
        head.append(f"    fix: {hint}")
    return "\n".join(head)


def report(res: dict) -> str:
    """Human-readable summary, one block per episode."""
    out = [f"{res.get('trace', 'trace')}: {res['events']} events, {res['threads']} threads, "
           f"{res['exchanges']} MsgSend exchanges over {fmt_us(res['span_us'])}  [{res['format']}]"]
    if res["exchanges"]:
        out.append(f"send-to-reply: median {fmt_us(res['median_send_to_reply_us'])}, "
                   f"max {fmt_us(res['max_send_to_reply_us'])}; served below the client's priority: "
                   f"{res['unprotected_exchanges']} of {res['exchanges']}")
    if res.get("mutex_waits"):
        out.append(f"mutex waits: {res['mutex_waits']}, median {fmt_us(res['median_mutex_wait_us'])}, "
                   f"max {fmt_us(res['max_mutex_wait_us'])}; holder below the waiter's priority: "
                   f"{res['unprotected_mutex_waits']} of {res['mutex_waits']}")
    if res["unresolved_exchanges"]:
        out.append(f"note: {res['unresolved_exchanges']} exchanges had no identifiable server thread and were not judged")
    if res["open_exchanges_skipped"]:
        out.append(f"note: {res['open_exchanges_skipped']} exchanges still open at the end were not replayed (trace too long)")
    if not res["episodes"]:
        out.append("no priority inversion found" if _judged(res) else
                   "no completed MsgSend exchange or mutex wait in this trace: nothing to judge")
        return "\n".join(out)
    out.append(f"{res['inversions']} priority inversion episode(s), {fmt_us(res['total_inversion_us'])} in total, "
               f"worst {fmt_us(res['worst_inversion_us'])}")
    for e in res["episodes"]:
        c, s = e["client"], e["server"]
        pre = ", ".join(f"tid {p['tid']} prio {p['priority']} ran {fmt_us(p['ran_us'])}" for p in e["preemptors"])
        out.append(f"#{e['id']}  {e['start']} -> {e['end']}{'  (still blocked at end of trace)' if e['open'] else ''}")
        what = "mutex wait" if e.get("kind") == "mutex" else "send-to-reply"
        out.append(f"    inverted for {fmt_us(e['inversion_us'])} of a {fmt_us(e['blocked_us'])} {what}")
        if e.get("kind") == "mutex":
            out.append(f"    thread pid {c['pid']} tid {c['tid']} prio {c['priority']}  waits for a mutex held by  "
                       f"pid {s['pid']} tid {s['tid']} prio {s['priority']}  preempted by  {pre}")
        else:
            out.append(f"    client pid {c['pid']} tid {c['tid']} prio {c['priority']}  blocked on  "
                       f"server pid {s['pid']} tid {s['tid']} prio {s['priority']}  preempted by  {pre}")
        out.append(f"    fix: {e['hint']}")
    return "\n".join(out)


def _judged(res: dict) -> int:
    """Blocking waits the detector could judge: MsgSend exchanges + mutex waits."""
    return res["exchanges"] + res.get("mutex_waits", 0)


def _waits(res: dict) -> str:
    m = res.get("mutex_waits", 0)
    return f"{res['exchanges']} exchanges" + (f" and {m} mutex waits" if m else "")


def gate(res: dict, max_inversions: int, min_exchanges: int = 1) -> tuple[bool, list[str]]:
    """CI check on a trace: fail when it holds more inversion episodes than allowed.

    `min_exchanges` counts MsgSend exchanges plus mutex waits: a trace with nothing to judge fails."""
    name = res.get("trace", "trace")
    if _judged(res) < min_exchanges:
        return False, [f"FAIL {name}: only {_waits(res)} (< {min_exchanges}); "
                       "an empty trace proves nothing"]
    n = res["inversions"]
    ok = n <= max_inversions
    lines = [f"{'PASS' if ok else 'FAIL'} {name}: {n} priority inversion episode(s) in "
             f"{_waits(res)} (limit {max_inversions})"
             + (f", worst {fmt_us(res['worst_inversion_us'])}" if n else "")]
    if not ok:
        lines += [f"  #{e['id']} {e['start']}: {fmt_us(e['inversion_us'])}: {e['hint']}" for e in res["episodes"][:5]]
    return ok, lines
