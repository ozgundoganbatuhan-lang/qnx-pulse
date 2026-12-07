"""pulseviz fix: mutex episodes in the detector, the patch catalog, the closed loop (fake target),
the optional Claude proposer (mocked client only, never the network), the replay of the recorded
live QNX runs in docs/evidence/fix, the CLI and the web endpoint."""
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace

HOST = Path(__file__).resolve().parents[1]
ROOT = HOST.parent
sys.path.insert(0, str(HOST))

from pulseviz import fixer  # noqa: E402
from pulseviz import inversions as inv  # noqa: E402

FIXDIR = ROOT / "docs" / "evidence" / "fix"
BUGS = ROOT / "codelab" / "bugs"

# waiter 1:1 prio 40 blocks on a mutex held by 1:2 prio 10; the prio-20 hog 1:3 runs 9 ms in between.
# Same event shape as the recorded QNX 8.0 trace of codelab/bugs/mutex_no_inherit.
MUTEX = """
0.000.100us CPU:00 THREAD:THRUNNING pid:1 tid:2 priority:10 policy:1
0.000.200us CPU:00 THREAD:THREADY pid:1 tid:2 priority:10 policy:1
0.000.210us CPU:00 THREAD:THRUNNING pid:1 tid:1 priority:40 policy:1
0.000.300us CPU:00 THREAD:THMUTEX pid:1 tid:1 priority:40 policy:1
0.000.310us CPU:00 THREAD:THRUNNING pid:1 tid:2 priority:10 policy:1
0.000.400us CPU:00 THREAD:THREADY pid:1 tid:2 priority:10 policy:1
0.000.410us CPU:00 THREAD:THRUNNING pid:1 tid:3 priority:20 policy:1
0.009.410us CPU:00 THREAD:THNANOSLEEP pid:1 tid:3 priority:20 policy:1
0.009.420us CPU:00 THREAD:THRUNNING pid:1 tid:2 priority:10 policy:1
0.009.500us CPU:00 THREAD:THREADY pid:1 tid:1 priority:40 policy:1
0.009.510us CPU:00 THREAD:THREADY pid:1 tid:2 priority:10 policy:1
0.009.520us CPU:00 THREAD:THRUNNING pid:1 tid:1 priority:40 policy:1
"""

# PTHREAD_PRIO_INHERIT: the kernel boosts the holder to 40 (as in the recorded fixed trace); the hog cannot run.
MUTEX_INHERIT = """
0.000.100us CPU:00 THREAD:THRUNNING pid:1 tid:2 priority:10 policy:1
0.000.200us CPU:00 THREAD:THREADY pid:1 tid:2 priority:10 policy:1
0.000.210us CPU:00 THREAD:THRUNNING pid:1 tid:1 priority:40 policy:1
0.000.250us CPU:00 THREAD:THREADY pid:1 tid:2 priority:40 policy:1
0.000.300us CPU:00 THREAD:THMUTEX pid:1 tid:1 priority:40 policy:1
0.000.310us CPU:00 THREAD:THRUNNING pid:1 tid:2 priority:40 policy:1
0.000.600us CPU:00 THREAD:THREADY pid:1 tid:1 priority:40 policy:1
0.000.610us CPU:00 THREAD:THREADY pid:1 tid:2 priority:10 policy:1
0.000.620us CPU:00 THREAD:THRUNNING pid:1 tid:1 priority:40 policy:1
0.000.700us CPU:00 THREAD:THNANOSLEEP pid:1 tid:1 priority:40 policy:1
0.000.710us CPU:00 THREAD:THRUNNING pid:1 tid:3 priority:20 policy:1
"""

# message passing: client 100:1 prio 40 -> fixed-priority server 200:1 prio 10, hog 300:1 prio 20
MSG_FIXED = """
0.000.100us CPU:00 THREAD:THRECEIVE pid:200 tid:1 priority:10 policy:1
0.001.000us CPU:00 THREAD:THRUNNING pid:100 tid:1 priority:40 policy:1
0.001.010us CPU:00 COMM:SND_MESSAGE rcvid:0x00000007 pid:200
0.001.020us CPU:00 THREAD:THREADY pid:200 tid:1 priority:10 policy:1
0.001.030us CPU:00 THREAD:THREPLY pid:100 tid:1 priority:40 policy:1
0.001.040us CPU:00 THREAD:THRUNNING pid:300 tid:1 priority:20 policy:1
0.003.040us CPU:00 THREAD:THNANOSLEEP pid:300 tid:1 priority:20 policy:1
0.003.050us CPU:00 THREAD:THRUNNING pid:200 tid:1 priority:10 policy:1
0.003.060us CPU:00 COMM:REC_MESSAGE rcvid:0x00000007 pid:100
0.003.100us CPU:00 COMM:REPLY_MESSAGE tid:1 pid:100
0.003.110us CPU:00 THREAD:THREADY pid:100 tid:1 priority:40 policy:1
0.003.120us CPU:00 THREAD:THRUNNING pid:100 tid:1 priority:40 policy:1
"""
MSG_INHERIT = MSG_FIXED.replace("THREADY pid:200 tid:1 priority:10", "THREADY pid:200 tid:1 priority:40") \
                       .replace("THRUNNING pid:200 tid:1 priority:10", "THRUNNING pid:200 tid:1 priority:40")

TWO_HOP_C = """#include <pthread.h>
#include <sys/neutrino.h>
/* comment: ChannelCreate(_NTO_CHF_FIXED_PRIORITY) here must not be patched */
int main(void)
{
    pthread_mutexattr_t attr;
    pthread_mutexattr_init(&attr);
    pthread_mutexattr_setprotocol(&attr, PTHREAD_PRIO_NONE);
    int chid = ChannelCreate(_NTO_CHF_FIXED_PRIORITY);
    return chid < 0;
}
"""


def trace_for(text: str) -> str:
    """What a QNX target 'shows' for a source in the fake runner: the outermost unfixed hop."""
    if "_NTO_CHF_FIXED_PRIORITY);" in text:
        return MSG_FIXED
    if "PTHREAD_PRIO_NONE" in text:
        return MUTEX
    return MSG_INHERIT + MUTEX_INHERIT.replace("pid:1 ", "pid:400 ")


class FakeRunner:
    live, label = True, "fake QNX target"
    seconds = 1

    def __init__(self, fail_build_if=None, trace=trace_for):
        self.fail_build_if, self.trace = fail_build_if, trace
        self.built: dict = {}

    def uname(self):
        return "QNX fake 8.0.0"

    def build(self, files, name):
        text = "".join(files.values())
        ok = not (self.fail_build_if and self.fail_build_if in text)
        self.built[name] = text
        return fixer.Build(ok, "fake qcc: " + ("ok" if ok else "error: undeclared"), name if ok else None, 0.1)

    def run(self, artifact, tag):
        text = self.built[artifact]
        return fixer.Run(True, self.trace(text), "RESULT program=x metric=lock_wait n=10 p50_ns=1000 "
                         f"p99_ns={9000000 if 'NONE' in text or 'PRIORITY);' in text else 50000} max_ns=9500000\n")


def src_dir(text=TWO_HOP_C):
    d = Path(tempfile.mkdtemp(prefix="qp-fix-"))
    (d / "main.c").write_text(text, encoding="utf-8")
    return d


class MutexDetector(unittest.TestCase):
    def test_mutex_without_inheritance_is_an_inversion(self):
        r = inv.analyze(MUTEX, timeline=True)
        self.assertEqual((r["mutex_waits"], r["inversions"], r["unprotected_mutex_waits"]), (1, 1, 1))
        e = r["episodes"][0]
        self.assertEqual(e["kind"], "mutex")
        self.assertEqual(e["inversion_us"], 9000)             # the hog ran 0.410 -> 9.410 ms
        self.assertEqual(e["blocked_us"], 9200)               # THMUTEX -> waiter READY
        self.assertEqual((e["client"]["tid"], e["client"]["priority"]), (1, 40))
        self.assertEqual((e["server"]["tid"], e["server"]["priority"]), (2, 10))
        self.assertEqual([(p["tid"], p["priority"]) for p in e["preemptors"]], [(3, 20)])
        self.assertIn("PTHREAD_PRIO_INHERIT", e["hint"])
        roles = {t["tid"]: t["role"] for t in r["timeline"]["threads"]}
        self.assertEqual(roles, {1: "waiter", 2: "holder", 3: "preemptor"})
        self.assertIn("waits for a mutex held by", inv.report(r))

    def test_inheriting_mutex_is_clean(self):
        r = inv.analyze(MUTEX_INHERIT)
        self.assertEqual((r["mutex_waits"], r["inversions"], r["unprotected_mutex_waits"]), (1, 0, 0))

    def test_unknown_holder_is_not_judged(self):
        t = "\n".join(line for line in MUTEX.strip().splitlines() if "THRUNNING pid:1 tid:2" not in line
                      and "THRUNNING pid:1 tid:3" not in line)
        r = inv.analyze(t)
        self.assertEqual((r["mutex_waits"], r["unresolved_mutex_waits"], r["inversions"]), (1, 1, 0))

    def test_gate_counts_mutex_waits(self):
        ok, lines = inv.gate(dict(inv.analyze(MUTEX), trace="m"), 0)
        self.assertFalse(ok)
        self.assertIn("0 exchanges and 1 mutex waits", lines[0])
        ok, lines = inv.gate(dict(inv.analyze(MUTEX_INHERIT), trace="m"), 0)
        self.assertTrue(ok, lines)                          # a mutex wait alone is something to judge

    def test_message_episodes_unchanged(self):
        r = inv.analyze(MSG_FIXED)
        self.assertEqual((r["exchanges"], r["inversions"], r["mutex_waits"]), (1, 1, 0))
        self.assertEqual(r["episodes"][0]["kind"], "message")


class Catalog(unittest.TestCase):
    def ev(self, text):
        return fixer.evidence(inv.analyze(text))

    def test_channel_flag_removed_in_every_spelling(self):
        ev = self.ev(MSG_FIXED)
        for before, after in (("ChannelCreate(_NTO_CHF_FIXED_PRIORITY);", "ChannelCreate(0);"),
                              ("ChannelCreate(_NTO_CHF_DISCONNECT | _NTO_CHF_FIXED_PRIORITY);",
                               "ChannelCreate(_NTO_CHF_DISCONNECT);"),
                              ("ChannelCreate(_NTO_CHF_FIXED_PRIORITY|_NTO_CHF_UNBLOCK);",
                               "ChannelCreate(_NTO_CHF_UNBLOCK);")):
            files = {"s.c": f"/* _NTO_CHF_FIXED_PRIORITY in a comment */\nint c = {before}\n"}
            c = fixer.fix_channel_inherit(ev, files)
            self.assertEqual(c.files["s.c"].splitlines()[1], f"int c = {after}")
            self.assertIn("_NTO_CHF_FIXED_PRIORITY in a comment", c.files["s.c"])
            self.assertEqual(c.where[0]["line"], 2)
            self.assertIn("-int c = ", c.diff)

    def test_evidence_decides_which_rule_applies(self):
        files = {"main.c": TWO_HOP_C}
        self.assertEqual([c.fix_id for c in fixer.catalog_candidates(self.ev(MSG_FIXED), files)], ["channel-inherit"])
        self.assertEqual([c.fix_id for c in fixer.catalog_candidates(self.ev(MUTEX), files)],
                         ["mutex-prio-inherit", "mutex-prio-ceiling"])
        self.assertEqual(fixer.catalog_candidates(self.ev(MSG_INHERIT), files), [])   # no episode, no patch
        self.assertEqual(fixer.catalog_candidates(self.ev(MUTEX), {"main.c": "int x;\n"}), [])  # nothing to edit

    def test_ceiling_is_set_to_the_highest_waiter(self):
        c = fixer.fix_mutex_ceiling(self.ev(MUTEX), {"main.c": TWO_HOP_C})
        self.assertIn("pthread_mutexattr_setprotocol(&attr, PTHREAD_PRIO_PROTECT);\n"
                      "    pthread_mutexattr_setprioceiling(&attr, 40);", c.files["main.c"])
        low = TWO_HOP_C.replace("PTHREAD_PRIO_NONE);", "PTHREAD_PRIO_PROTECT);\n    pthread_mutexattr_setprioceiling(&attr, 15);")
        c = fixer.fix_mutex_ceiling(self.ev(MUTEX), {"main.c": low})
        self.assertIn("pthread_mutexattr_setprioceiling(&attr, 40);", c.files["main.c"])
        self.assertNotIn(", 15)", c.files["main.c"])

    def test_notes_name_suspicious_lines_without_evidence(self):
        notes = fixer.source_notes({"main.c": TWO_HOP_C}, self.ev(MSG_FIXED))
        self.assertEqual(len(notes), 1)
        self.assertIn("main.c:8 uses PTHREAD_PRIO_NONE", notes[0])

    def test_unified_diff_round_trip(self):
        files = {"main.c": TWO_HOP_C}
        c = fixer.fix_mutex_inherit(self.ev(MUTEX), files)
        self.assertEqual(fixer.apply_unified_diff(files, c.diff), c.files)
        with self.assertRaises(ValueError):
            fixer.apply_unified_diff({"main.c": "other\n"}, c.diff)
        with self.assertRaises(ValueError):
            fixer.apply_unified_diff(files, c.diff.replace("main.c", "evil.c"))


class Loop(unittest.TestCase):
    def test_two_hop_needs_two_attempts_and_a_new_trace(self):
        d = src_dir()
        rep = fixer.run_fix(d, FakeRunner(), log=lambda m: None)
        self.assertEqual(rep["status"], "fixed")
        self.assertEqual([a["verdict"] for a in rep["attempts"]], ["improved", "pass"])
        self.assertEqual([a["fix_id"] for a in rep["attempts"]], ["channel-inherit", "mutex-prio-inherit"])
        self.assertEqual(rep["attempts"][0]["targeted"], {"kind": "message", "before": 1, "after": 0})
        self.assertTrue(any("PTHREAD_PRIO_NONE" in n for n in rep["attempts"][0]["notes"]))
        diff = rep["final"]["diff"]
        self.assertIn("+    int chid = ChannelCreate(0);", diff)
        self.assertIn("+    pthread_mutexattr_setprotocol(&attr, PTHREAD_PRIO_INHERIT);", diff)
        self.assertEqual(rep["final"]["stamp"]["inversions_before"], 1)
        self.assertEqual(rep["final"]["stamp"]["inversions_after"], 0)
        self.assertEqual(rep["final"]["stamp"]["p99_ns"], [9000000, 50000, 180.0])
        self.assertEqual((d / "main.c").read_text(), TWO_HOP_C)              # the sources are never modified
        self.assertEqual(rep["proposer"]["kind"], "catalog")
        self.assertIn("no LLM", rep["proposer"]["label"])
        self.assertIn("FIXED: 1 -> 0", fixer.format_report(rep))

    def test_build_failure_is_reverted_and_the_next_candidate_tried(self):
        d = src_dir(TWO_HOP_C.replace("ChannelCreate(_NTO_CHF_FIXED_PRIORITY)", "ChannelCreate(0)"))
        rep = fixer.run_fix(d, FakeRunner(fail_build_if="PTHREAD_PRIO_INHERIT"), log=lambda m: None)
        self.assertEqual([(a["fix_id"], a["verdict"]) for a in rep["attempts"]],
                         [("mutex-prio-inherit", "build-failed"), ("mutex-prio-ceiling", "pass")])
        self.assertNotIn("PTHREAD_PRIO_INHERIT", rep["final"]["diff"])

    def test_no_improvement_stops_after_the_catalog_runs_out(self):
        d = src_dir(TWO_HOP_C.replace("ChannelCreate(_NTO_CHF_FIXED_PRIORITY)", "ChannelCreate(0)"))
        rep = fixer.run_fix(d, FakeRunner(trace=lambda t: MUTEX), log=lambda m: None)
        self.assertEqual([a["verdict"] for a in rep["attempts"]], ["no-improvement", "no-improvement", "no-candidate"])
        self.assertEqual(rep["status"], "not-fixed")
        self.assertEqual(rep["attempts_used"], 2)
        self.assertEqual(rep["final"]["diff"], "")                          # nothing kept

    def test_at_most_max_attempts(self):
        d = src_dir()
        rep = fixer.run_fix(d, FakeRunner(trace=lambda t: MSG_FIXED + MUTEX), max_attempts=1, log=lambda m: None)
        self.assertEqual(len(rep["attempts"]), 1)
        rep = fixer.run_fix(d, FakeRunner(trace=lambda t: MSG_FIXED + MUTEX), log=lambda m: None)
        self.assertLessEqual(len(rep["attempts"]), fixer.MAX_ATTEMPTS)
        self.assertNotEqual(rep["status"], "fixed")

    def test_zero_episodes_without_a_finished_program_is_not_a_pass(self):
        class Crash(FakeRunner):
            def run(self, artifact, tag):
                r = super().run(artifact, tag)
                return fixer.Run(True, r.trace, "Memory fault (core dumped)\n")
        one_hop = TWO_HOP_C.replace("PTHREAD_PRIO_NONE", "PTHREAD_PRIO_INHERIT")
        rep = fixer.run_fix(src_dir(one_hop), Crash(), trace_text=MSG_FIXED, max_attempts=1, log=lambda m: None)
        self.assertNotEqual(rep["status"], "fixed")
        self.assertIn("no RESULT line", rep["attempts"][0]["gate"][0])
        only_foreign = "\n".join(l for l in MSG_INHERIT.strip().splitlines() if "pid:200" not in l)  # server filtered out
        rep = fixer.run_fix(src_dir(one_hop), FakeRunner(trace=lambda t: only_foreign), trace_text=MSG_FIXED,
                            max_attempts=1, log=lambda m: None)
        self.assertNotEqual(rep["status"], "fixed")
        self.assertIn("nothing", rep["attempts"][0]["gate"][0].replace("no MsgSend or mutex wait", "nothing"))

    def test_clean_trace_needs_no_fix(self):
        rep = fixer.run_fix(src_dir(), FakeRunner(), trace_text=MSG_INHERIT, log=lambda m: None)
        self.assertEqual(rep["status"], "clean")
        self.assertEqual(rep["attempts"], [])

    def test_without_a_target_the_patch_is_unverified(self):
        rep = fixer.run_fix(src_dir(), None, trace_text=MSG_FIXED, log=lambda m: None)
        self.assertEqual(rep["status"], "unverified")
        self.assertEqual(rep["attempts"][0]["verdict"], "unverified")
        self.assertFalse(rep["target"]["live"])
        self.assertIn("NOT built, NOT measured", fixer.format_report(rep))


class MockClaude:
    """Stands in for anthropic.Anthropic(): records the request, answers with a propose_patch tool call."""

    def __init__(self, diffs):
        self.diffs, self.requests = list(diffs), []
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kw):
        self.requests.append(kw)
        diff = self.diffs.pop(0)
        return SimpleNamespace(
            content=[SimpleNamespace(type="tool_use", name="propose_patch",
                                     input={"fix_id": "llm-fix", "title": "LLM patch", "rationale": "because",
                                            "unified_diff": diff})],
            usage=SimpleNamespace(input_tokens=1234, output_tokens=56), stop_reason="tool_use")


class ClaudePath(unittest.TestCase):
    def test_mocked_claude_patch_goes_through_the_same_build_run_gate(self):
        d = src_dir(TWO_HOP_C.replace("ChannelCreate(_NTO_CHF_FIXED_PRIORITY)", "ChannelCreate(0)"))
        good = fixer.fix_mutex_inherit(fixer.evidence(inv.analyze(MUTEX)), fixer.load_sources(d)).diff
        bad = good.replace("pthread_mutexattr_init(&attr);", "no such line;")
        with tempfile.TemporaryDirectory() as tmp:
            cost = Path(tmp) / "costs.jsonl"
            client = MockClaude([bad, good])
            prop = fixer.ClaudeProposer(client=client, cost_log=cost)
            rep = fixer.run_fix(d, FakeRunner(), prop, log=lambda m: None)
            self.assertEqual([a["verdict"] for a in rep["attempts"]], ["rejected", "pass"])
            self.assertIn("patch rejected", rep["attempts"][0]["message"])
            self.assertEqual(rep["status"], "fixed")
            self.assertEqual(rep["proposer"]["kind"], "claude")
            self.assertEqual(rep["attempts"][1]["proposer"], "claude")
            req = client.requests[0]
            self.assertEqual(req["tools"][0]["name"], "propose_patch")
            self.assertEqual(req["tool_choice"], {"type": "tool", "name": "propose_patch"})
            self.assertIn("PTHREAD_PRIO_NONE", req["messages"][0]["content"])       # sources + evidence sent
            rows = [json.loads(x) for x in cost.read_text().splitlines()]
            self.assertEqual([r["input_tokens"] for r in rows], [1234, 1234])

    def test_claude_needs_an_explicit_key(self):
        env = os.environ.pop("ANTHROPIC_API_KEY", None)
        try:
            with self.assertRaises(RuntimeError):
                fixer.ClaudeProposer()
        finally:
            if env is not None:
                os.environ["ANTHROPIC_API_KEY"] = env

    def test_default_path_never_loads_an_llm_sdk(self):
        code = ("import sys; sys.path.insert(0, %r); from pulseviz import fixer; "
                "r = fixer.run_fix(%r, fixer.ReplayRunner(%r), log=lambda m: None); "
                "assert r['status'] == 'fixed', r['status']; assert 'anthropic' not in sys.modules; print('ok')"
                % (str(HOST), str(BUGS / "two_hop"), str(FIXDIR / "two_hop")))
        p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                           env={k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"})
        self.assertEqual(p.stdout.strip(), "ok", p.stderr)


class RecordedQnxRuns(unittest.TestCase):
    """docs/evidence/fix/<bug>: traces recorded by `pulseviz fix --target qemu --record` on QNX 8.0 (QEMU TCG)."""
    EXPECT = {"fixed_prio_channel": ["channel-inherit"], "mutex_no_inherit": ["mutex-prio-inherit"],
              "two_hop": ["channel-inherit", "mutex-prio-inherit"],
              "prio_drop_server": ["server-keep-inherited-priority"]}

    def test_the_recorded_traces_say_what_the_reports_say(self):
        for bug in self.EXPECT:
            idx = json.loads((FIXDIR / bug / "index.json").read_text())
            base = idx["runs"][fixer.source_hash(fixer.load_sources(BUGS / bug))]
            res = inv.analyze((FIXDIR / bug / base["trace"]).read_text())
            self.assertGreater(res["inversions"], 0, bug)
            self.assertIn("QNX qnxpulse 8.0.0", idx["uname"])
            self.assertIn("RESULT program=" + bug, base["output"])
            live = json.loads((FIXDIR / bug / "report.json").read_text())
            self.assertTrue(live["target"]["live"], bug)                      # the committed report is the live one
            self.assertEqual(live["status"], "fixed", bug)
            self.assertEqual(live["before"]["inversions"], res["inversions"], bug)

    def test_replay_reaches_the_same_verdicts_without_qnx(self):
        for bug, fixes in self.EXPECT.items():
            rep = fixer.run_fix(BUGS / bug, fixer.ReplayRunner(FIXDIR / bug), log=lambda m: None)
            self.assertEqual(rep["status"], "fixed", bug)
            self.assertTrue(rep["target"]["replay"])
            self.assertFalse(rep["target"]["live"])
            self.assertEqual([a["fix_id"] for a in rep["attempts"]], fixes, bug)
            self.assertEqual(rep["attempts"][-1]["inversions_after"], 0)
            live = json.loads((FIXDIR / bug / "report.json").read_text())
            self.assertEqual(rep["final"]["diff"], live["final"]["diff"], bug)

    def test_replay_never_invents_a_result(self):
        d = src_dir((BUGS / "mutex_no_inherit" / "main.c").read_text().replace("spin_us(800)", "spin_us(801)"))
        rr = fixer.ReplayRunner(FIXDIR / "mutex_no_inherit")
        b = rr.build(fixer.load_sources(d), "x")
        self.assertFalse(b.ok)
        self.assertIn("not in the recording", b.log)

    def test_bug_programs_are_labelled_as_training_bugs(self):
        for bug in self.EXPECT:
            self.assertIn("DELIBERATE TRAINING BUG", (BUGS / bug / "main.c").read_text())
            self.assertIn("deliberate", (BUGS / bug / "README.md").read_text().lower())


# Round 5 regressions. The server set its own priority to 12, but the trace first saw the thread at the
# default 10 (before pthread_setschedparam): the round-4 planner misread that as "already boosted".
MSG_OWN_PRIO = ("0.000.050us CPU:00 THREAD:THRUNNING pid:200 tid:1 priority:10 policy:1\n"
                + MSG_FIXED.replace("pid:200 tid:1 priority:10", "pid:200 tid:1 priority:12"))

# inheritance works (server READY/RUNNING at 40 after the send), then the server lowers itself to 10
MSG_DROP = """
0.000.100us CPU:00 THREAD:THRECEIVE pid:200 tid:1 priority:10 policy:1
0.001.000us CPU:00 THREAD:THRUNNING pid:100 tid:1 priority:40 policy:1
0.001.010us CPU:00 COMM:SND_MESSAGE rcvid:0x00000007 pid:200
0.001.020us CPU:00 THREAD:THREADY pid:200 tid:1 priority:40 policy:1
0.001.030us CPU:00 THREAD:THREPLY pid:100 tid:1 priority:40 policy:1
0.001.040us CPU:00 THREAD:THRUNNING pid:200 tid:1 priority:40 policy:1
0.001.050us CPU:00 COMM:REC_MESSAGE rcvid:0x00000007 pid:100
0.001.100us CPU:00 THREAD:THREADY pid:200 tid:1 priority:10 policy:1
0.001.110us CPU:00 THREAD:THRUNNING pid:300 tid:1 priority:20 policy:1
0.003.110us CPU:00 THREAD:THNANOSLEEP pid:300 tid:1 priority:20 policy:1
0.003.120us CPU:00 THREAD:THRUNNING pid:200 tid:1 priority:10 policy:1
0.003.150us CPU:00 COMM:REPLY_MESSAGE tid:1 pid:100
0.003.160us CPU:00 THREAD:THREADY pid:100 tid:1 priority:40 policy:1
0.003.170us CPU:00 THREAD:THRUNNING pid:100 tid:1 priority:40 policy:1
"""

DROP_C = """#include <pthread.h>
#include <sys/neutrino.h>
static int chid;
static struct sched_param p;
static void background(void)
{
    pthread_setschedprio(pthread_self(), 10);
}
static void *srv(void *a)
{
    char buf[8];
    pthread_setschedprio(pthread_self(), 10);
    for (;;) {
        rcvid_t r = MsgReceive(chid, buf, sizeof buf, NULL);
        int rc = pthread_setschedprio(pthread_self(), 10);
        background();
        if (rc == 0) SchedSet(0, 0, SCHED_NOCHANGE, &p);
        MsgReply(r, EOK, 0, 0);
        background();
    }
    return a;
}
"""


class Round5Planner(unittest.TestCase):
    """The planner decides from each wait in the trace, never from the first priority the trace saw."""

    def ev(self, text):
        return fixer.evidence(inv.analyze(text))

    def test_server_with_its_own_priority_is_not_mistaken_for_boosted(self):
        ev = self.ev(MSG_OWN_PRIO)
        k = ev["kinds"]["message"]
        self.assertEqual((k["holder_priority"], k["holder_base_priority"]), (12, 10))
        self.assertEqual(k["inheritance"], {"not-inherited": 1})
        self.assertEqual([c.fix_id for c in fixer.catalog_candidates(ev, {"main.c": TWO_HOP_C})], ["channel-inherit"])

    def test_round4_heldout_trace_now_gets_the_channel_fix(self):
        d = FIXDIR / "heldout_pipeline" / "round4-no-candidate"
        old = json.loads((d / "report.json").read_text())
        self.assertEqual(old["attempts"][0]["verdict"], "no-candidate")       # what round 4 recorded
        ev = fixer.evidence(inv.analyze((d / "trace-2cec8bed2b3d.txt").read_text()))
        self.assertEqual(ev["kinds"]["message"]["inheritance"], {"not-inherited": 44})
        c = fixer.catalog_candidates(ev, fixer.load_sources(BUGS / "heldout_pipeline"))
        self.assertEqual(c[0].fix_id, "channel-inherit")
        self.assertIn("+    fusion_chid = ChannelCreate(_NTO_CHF_DISCONNECT);", c[0].diff)

    def test_inheritance_classes(self):
        for trace, want in ((MSG_FIXED, "not-inherited"), (MSG_DROP, "dropped")):
            self.assertEqual(self.ev(trace)["kinds"]["message"]["inheritance"], {want: 1})
        late = {"client": {"priority": 45}, "server": {"priority": 9, "priority_at_reply": 45}}
        self.assertEqual(fixer._inheritance(late), "late")
        startup = {"client": {"priority": 45}, "server": {"priority": 9, "priority_at_reply": 45, "received_before": False}}
        self.assertEqual(fixer._inheritance(startup), "late-startup")
        self.assertEqual(fixer._inheritance({**startup, "kind": "mutex"}), "late")     # association is a channel notion
        self.assertEqual(fixer._inheritance({**startup, "server": {**startup["server"], "received_before": None}}), "late")
        old_report = {"client": {"priority": 40}, "server": {"priority": 10}}     # pre-round-5 episode fields
        self.assertEqual(fixer._inheritance(old_report), "not-inherited")

    def test_dropped_priority_is_patched_only_between_receive_and_reply(self):
        ev = self.ev(MSG_DROP)
        cands = fixer.catalog_candidates(ev, {"main.c": DROP_C})
        self.assertEqual([c.fix_id for c in cands], ["server-keep-inherited-priority"])
        c = cands[0]
        self.assertEqual([w["line"] for w in c.where], [15, 16, 17])
        out = c.files["main.c"].splitlines()
        self.assertTrue(out[14].startswith("        int rc = 0; /* pulseviz fix: removed pthread_setschedprio()"))
        self.assertTrue(out[15].startswith("        (void)0; /* pulseviz fix: removed background()"))
        self.assertTrue(out[16].startswith("        if (rc == 0) (void)0; /* pulseviz fix: removed SchedSet()"))
        self.assertEqual(out[11], "    pthread_setschedprio(pthread_self(), 10);")          # before MsgReceive
        self.assertEqual(out[18], "        background();")                                 # after MsgReply
        self.assertEqual(out[6], "    pthread_setschedprio(pthread_self(), 10);")            # the helper itself
        self.assertEqual(fixer.apply_unified_diff({"main.c": DROP_C}, c.diff), c.files)

    def test_rules_need_their_own_evidence(self):
        self.assertIsNone(fixer.fix_server_prio_drop(self.ev(MSG_FIXED), {"main.c": DROP_C}))
        self.assertIsNone(fixer.fix_channel_inherit(self.ev(MSG_DROP), {"main.c": TWO_HOP_C}))
        self.assertIsNone(fixer.fix_server_prio_drop(self.ev(MSG_DROP), {"main.c": TWO_HOP_C}))   # nothing to edit

    def test_prio_none_anywhere_becomes_inherit(self):
        ev = self.ev(MUTEX)
        for before, after in (("make_lock(&m, PTHREAD_PRIO_NONE);", "make_lock(&m, PTHREAD_PRIO_INHERIT);"),
                              ("static const int proto = PTHREAD_PRIO_NONE;", "static const int proto = PTHREAD_PRIO_INHERIT;"),
                              ("attr.__protocol = PTHREAD_PRIO_NONE;", "attr.__protocol = PTHREAD_PRIO_INHERIT;")):
            c = fixer.fix_mutex_inherit(ev, {"m.c": f"// PTHREAD_PRIO_NONE in a comment\n{before}\n"})
            self.assertEqual(c.files["m.c"], f"// PTHREAD_PRIO_NONE in a comment\n{after}\n")


SERVER_POOL_C = """#include <pthread.h>
#include <sys/neutrino.h>
static int chid;
static void serve_loop(void)
{
    char b[8];
    for (;;) {
        rcvid_t id = MsgReceive(chid, b, 8, NULL);
        MsgReply(id, 0, b, 8);
    }
}
static void *worker(void *a)
{
    serve_loop();
    return 0;
}
static void *hog(void *a)
{
    for (;;) ;
    return 0;
}
int main(void)
{
    pthread_t t[2], h;
    pthread_attr_t attr;
    int rc;
    chid = ChannelCreate(0);
    for (int i = 0; i < 2; i++)
        rc = pthread_create(&t[i], &attr, worker, NULL);
    pthread_create(NULL, NULL, worker, NULL);
    pthread_create(&h, NULL, hog, NULL);
    if (pthread_create(&h, NULL, worker, NULL) != 0) return 1;
    return rc;
}
"""


class StartupRace(unittest.TestCase):
    """`late-startup`: QNX associates a thread with a channel at its first MsgReceive and can only boost
    associated threads, so a request sent before that waits at the server's own priority."""
    ROUND5 = FIXDIR / "heldout_chain" / "round5-no-candidate"

    def startup_ev(self):
        return fixer.evidence(inv.analyze((self.ROUND5 / "trace-a90d25a77e34.txt").read_text()))

    def test_detector_sees_the_server_had_never_received(self):
        res = inv.analyze((self.ROUND5 / "trace-a90d25a77e34.txt").read_text())
        (e,) = res["episodes"]
        self.assertIs(e["server"]["received_before"], False)
        self.assertTrue(e["hint"].startswith("start-up race:"))
        # every other recorded live episode was either a fixed-priority channel or a mutex: not start-up races
        for bug in ("fixed_prio_channel", "two_hop", "prio_drop_server", "heldout_pipeline"):
            for f in (FIXDIR / bug).glob("trace-*.txt"):
                for ep in inv.analyze(f.read_text())["episodes"]:
                    self.assertNotEqual(fixer._inheritance(ep), "late-startup", f)

    def test_round5_failure_now_gets_the_start_up_rule(self):
        old = json.loads((self.ROUND5 / "report.json").read_text())
        self.assertEqual(old["attempts"][-1]["verdict"], "no-candidate")              # what round 5 recorded
        self.assertEqual(old["attempts"][-1]["evidence"]["kinds"]["message"]["inheritance"], {"late": 1})
        ev = self.startup_ev()
        self.assertEqual(ev["kinds"]["message"]["inheritance"], {"late-startup": 1})
        after1 = fixer.apply_unified_diff(fixer.load_sources(BUGS / "heldout_chain"), old["attempts"][0]["diff"])
        (c,) = fixer.catalog_candidates(ev, after1)
        self.assertEqual(c.fix_id, "server-receive-ready")
        self.assertIn("+    { pthread_create(&th, NULL, tile_service, NULL); pulseviz_wait_receive_ready(th); }", c.diff)
        self.assertIn("+    { pthread_create(&th, NULL, route_service, &tile_coid); pulseviz_wait_receive_ready(th); }", c.diff)
        self.assertNotIn("logger()", c.diff)                                         # not a server: untouched
        self.assertIn("DCMD_PROC_TIDSTATUS", c.files["main.c"])
        self.assertEqual(fixer.apply_unified_diff(after1, c.diff), c.files)

    def test_rule_reaches_receive_through_helpers_and_keeps_odd_call_sites(self):
        c = fixer.fix_server_receive_ready(self.startup_ev(), {"s.c": SERVER_POOL_C})
        out = c.files["s.c"]
        # via serve_loop(), and still inside the brace-less for loop (round 6: a separate line fell outside it)
        self.assertIn("    for (int i = 0; i < 2; i++)\n"
                      "        { rc = pthread_create(&t[i], &attr, worker, NULL); pulseviz_wait_receive_ready(t[i]); }", out)
        self.assertEqual(out.count("pulseviz_wait_receive_ready(") - 1, 1)          # helper definition + 1 call
        self.assertNotIn("pulseviz_wait_receive_ready(h)", out)                     # hog never receives
        self.assertIn("pthread_create(NULL, NULL, worker, NULL);\n    pthread_create(&h", out)   # no tid kept
        self.assertIsNone(fixer.fix_server_receive_ready(self.startup_ev(), c.files))   # applied once only

    def test_resource_manager_threads_count_as_servers(self):
        src = ("#include <sys/dispatch.h>\n#include <pthread.h>\nstatic dispatch_t *dpp;\n"
               "static void *rm_thread(void *a)\n{\n    dispatch_context_t *ctp = dispatch_context_alloc(dpp);\n"
               "    for (;;) {\n        ctp = dispatch_block(ctp);\n        dispatch_handler(ctp);\n    }\n}\n"
               "int main(void)\n{\n    pthread_t rm;\n    pthread_create(&rm, NULL, rm_thread, NULL);\n    return 0;\n}\n")
        c = fixer.fix_server_receive_ready(self.startup_ev(), {"rm.c": src})
        self.assertIn("    { pthread_create(&rm, NULL, rm_thread, NULL); pulseviz_wait_receive_ready(rm); }",
                      c.files["rm.c"])

    def test_rule_needs_start_up_evidence(self):
        late_only = {"kinds": {"message": {"episodes": 1, "waiter_priority": 45, "holder_priority": 9,
                                           "preemptor_priority": 30, "inheritance": {"late": 1}}}}
        self.assertIsNone(fixer.fix_server_receive_ready(late_only, {"s.c": SERVER_POOL_C}))
        fixed = fixer.evidence(inv.analyze(MSG_FIXED))
        self.assertIsNone(fixer.fix_server_receive_ready(fixed, {"s.c": SERVER_POOL_C}))


class HeldOut(unittest.TestCase):
    """Held-out bugs: written after the catalog was frozen, run live ONCE (docs/evidence/fix/<bug>).
    The replay must reproduce the live verdict, pass or fail."""
    EXPECT = {"heldout_pipeline": ("fixed", ["channel-inherit", "mutex-prio-inherit"]),
              "heldout_lock_factory": ("fixed", ["mutex-prio-inherit"]),
              "heldout_chain": ("fixed", ["channel-inherit"]),     # round 6 re-run (dev case, not held out)
              "heldout_resmgr": ("fixed", ["channel-inherit"]),    # round 6 held-out (frozen planner)
              "heldout_warmup": ("fixed", ["server-receive-ready"])}   # round 6 re-test after the post-freeze fix

    def test_replay_reproduces_the_live_held_out_verdicts(self):
        for bug, (status, fixes) in self.EXPECT.items():
            live = json.loads((FIXDIR / bug / "report.json").read_text())
            self.assertTrue(live["target"]["live"], bug)
            self.assertEqual(live["status"], status, bug)
            rep = fixer.run_fix(BUGS / bug, fixer.ReplayRunner(FIXDIR / bug), log=lambda m: None)
            self.assertEqual(rep["status"], status, bug)
            self.assertEqual([a.get("fix_id") for a in rep["attempts"]], fixes, bug)
            self.assertEqual(rep["final"]["diff"], live["final"]["diff"], bug)
            self.assertIn("HELD-OUT", (BUGS / bug / "main.c").read_text())

    def test_round6_first_contact_results_are_kept_unedited(self):
        d = FIXDIR / "heldout_warmup" / "round6-build-failed"
        rep = json.loads((d / "report.json").read_text())
        self.assertTrue(rep["target"]["live"])
        self.assertEqual(rep["status"], "not-fixed")
        self.assertEqual([(a.get("fix_id"), a["verdict"]) for a in rep["attempts"]],
                         [("server-receive-ready", "build-failed"), (None, "no-candidate")])
        self.assertIn("for (int i = 0; i < POOL; i++)\n         pthread_create(&pool[i], &attr, calib_worker, table[i]);\n"
                      "+        pulseviz_wait_receive_ready(pool[i]);", rep["attempts"][0]["diff"])   # outside the loop
        r1 = json.loads((FIXDIR / "heldout_resmgr" / "run1-program-failed" / "report.json").read_text())
        self.assertEqual(r1["status"], "clean")                      # what the frozen planner said, wrongly
        self.assertIn("open: No such file or directory", r1["before"].get("output", "") +
                      (FIXDIR / "heldout_resmgr" / "run1-program-failed" / "index.json").read_text())
        freeze = (FIXDIR / "round6-freeze.txt").read_text()
        for f in ("fixer.py", "inversions.py"):
            self.assertRegex(freeze, r"[0-9a-f]{64}  host/pulseviz/" + f)

    def test_a_failed_program_is_not_clean(self):
        d = FIXDIR / "heldout_resmgr" / "run1-program-failed"
        rec = next(iter(json.loads((d / "index.json").read_text())["runs"].values()))
        trace = (d / rec["trace"]).read_text()

        class Failed(FakeRunner):                # replays the recorded failed run: no RESULT line, 0 episodes
            def run(self, artifact, tag):
                return fixer.Run(True, trace, rec["output"])
        rep = fixer.run_fix(src_dir(), Failed(), log=lambda m: None)
        self.assertEqual(rep["status"], "error")
        self.assertIn("no RESULT line", rep["message"])
        self.assertIn("open: No such file or directory", rep["output"])

    def test_race_check_counts(self):
        s = json.loads((FIXDIR / "heldout_chain" / "race-check" / "summary.json").read_text())
        raced = {v: sum(1 for r in s["runs"] if r["variant"] == v and r["inheritance"].get("late-startup"))
                 for v in ("A", "B")}
        runs = {v: sum(1 for r in s["runs"] if r["variant"] == v) for v in ("A", "B")}
        self.assertEqual((runs, raced), ({"A": 8, "B": 8}, {"A": 6, "B": 0}))
        self.assertTrue(all(r["episodes"] == 0 for r in s["runs"] if r["variant"] == "B"))

    def test_the_round5_chain_failure_is_kept_unedited(self):
        live = json.loads((FIXDIR / "heldout_chain" / "round5-no-candidate" / "report.json").read_text())
        self.assertEqual(live["attempts"][0]["targeted"], {"kind": "message", "before": 131, "after": 1})
        last = live["attempts"][-1]
        self.assertEqual(last["verdict"], "no-candidate")
        self.assertEqual(last["evidence"]["kinds"]["message"]["inheritance"], {"late": 1})


def run_cli(*args, env=None):
    return subprocess.run([sys.executable, "-m", "pulseviz", *args], cwd=HOST, capture_output=True, text=True,
                          timeout=120, env=env)


class Cli(unittest.TestCase):
    def test_replay_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "r.json"
            p = run_cli("fix", "--src", str(BUGS / "two_hop"), "--target", "replay", "--report", str(out))
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertIn("REPLAY", p.stdout)
            self.assertIn("FIXED:", p.stdout)
            self.assertEqual(json.loads(out.read_text())["status"], "fixed")

    def test_dry_run_proposes_but_does_not_claim(self):
        idx = json.loads((FIXDIR / "fixed_prio_channel" / "index.json").read_text())
        h = fixer.source_hash(fixer.load_sources(BUGS / "fixed_prio_channel"))
        trace = FIXDIR / "fixed_prio_channel" / idx["runs"][h]["trace"]
        p = run_cli("fix", str(trace), "--src", str(BUGS / "fixed_prio_channel"), "--dry-run")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("NOT built, NOT measured", p.stdout)
        self.assertIn("+    chid = ChannelCreate(0);", p.stdout)

    def test_claude_without_key_refuses(self):
        env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}
        p = run_cli("fix", "--src", str(BUGS / "two_hop"), "--target", "replay", "--proposer", "claude", env=env)
        self.assertEqual(p.returncode, 2)
        self.assertIn("ANTHROPIC_API_KEY", p.stderr)


class Web(unittest.TestCase):
    def test_fix_endpoint_and_card(self):
        from http.server import ThreadingHTTPServer
        from pulseviz.sources import SimSource, wait_first
        from pulseviz.web import make_handler
        rep = json.loads((FIXDIR / "two_hop" / "report.json").read_text())
        src = SimSource(seed=1)
        wait_first(src, 5)
        for fix, want in ((rep, "fixed"), (None, None)):
            httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(src, fix=fix))
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{httpd.server_address[1]}/api/fix") as r:
                    self.assertEqual(json.load(r).get("status"), want)
                with urllib.request.urlopen(f"http://127.0.0.1:{httpd.server_address[1]}/") as r:
                    self.assertIn('id="fixCard"', r.read().decode())
            finally:
                httpd.shutdown()
                httpd.server_close()
        src.close()


class XferServer(unittest.TestCase):
    def test_put_get_and_name_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = socket.socket()
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
            s.close()
            p = subprocess.Popen([sys.executable, str(ROOT / "scripts" / "xfer-server.py"), tmp, str(port)])
            try:
                base = f"http://127.0.0.1:{port}"
                for _ in range(50):
                    try:
                        urllib.request.urlopen(base + "/nothing")
                    except urllib.error.HTTPError:
                        break
                    except OSError:
                        time.sleep(0.1)
                urllib.request.urlopen(urllib.request.Request(base + "/t.txt", data=b"trace", method="PUT"))
                self.assertEqual((Path(tmp) / "t.txt").read_bytes(), b"trace")
                with urllib.request.urlopen(base + "/t.txt") as r:
                    self.assertEqual(r.read(), b"trace")
                for bad in ("/../x", "/.hidden", "/a/b"):
                    with self.assertRaises(urllib.error.HTTPError) as cm:
                        urllib.request.urlopen(urllib.request.Request(base + bad, data=b"x", method="PUT"))
                    self.assertEqual(cm.exception.code, 400)
            finally:
                p.terminate()
                p.wait(5)


if __name__ == "__main__":
    unittest.main()
