"""Priority-inversion detector: synthetic traceprinter snippets + the three committed QNX 8.0 traces."""
import json
import subprocess
import sys
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

HOST = Path(__file__).resolve().parents[1]
ROOT = HOST.parent
sys.path.insert(0, str(HOST))

from pulseviz import inversions as inv  # noqa: E402
from pulseviz.sources import SimSource, wait_first  # noqa: E402

EVID = ROOT / "docs" / "evidence"

# client 100:1 prio 40, server 200:1 prio 10 on a fixed-priority channel, hog 300:1 prio 20, one CPU.
FIXED = """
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

# Same exchange on an inheriting channel: the server becomes ready at the client's priority.
INHERIT = FIXED.replace("THREADY pid:200 tid:1 priority:10", "THREADY pid:200 tid:1 priority:40") \
               .replace("THRUNNING pid:200 tid:1 priority:10", "THRUNNING pid:200 tid:1 priority:40")


class Synthetic(unittest.TestCase):
    def test_fixed_priority_channel_is_an_inversion(self):
        r = inv.analyze(FIXED)
        self.assertEqual((r["exchanges"], r["inversions"], r["unprotected_exchanges"]), (1, 1, 1))
        e = r["episodes"][0]
        self.assertEqual(e["inversion_us"], 2000)            # the hog ran 1.040 -> 3.040 ms
        self.assertEqual(e["blocked_us"], 2090)              # SND_MESSAGE -> REPLY_MESSAGE
        self.assertEqual((e["start"], e["end"]), ("0.001.010us", "0.003.100us"))
        self.assertEqual((e["client"]["pid"], e["client"]["priority"]), (100, 40))
        self.assertEqual((e["server"]["pid"], e["server"]["priority"]), (200, 10))
        self.assertEqual([(p["pid"], p["priority"], p["ran_us"]) for p in e["preemptors"]], [(300, 20, 2000)])
        self.assertIn("_NTO_CHF_FIXED_PRIORITY", e["hint"])
        self.assertIn("above priority 20", e["hint"])
        self.assertFalse(e["open"])

    def test_inheriting_channel_is_clean(self):
        r = inv.analyze(INHERIT)
        self.assertEqual((r["exchanges"], r["inversions"], r["unprotected_exchanges"]), (1, 0, 0))

    def test_a_thread_above_the_client_is_not_an_inversion(self):
        r = inv.analyze(FIXED.replace("pid:300 tid:1 priority:20", "pid:300 tid:1 priority:50"))
        self.assertEqual(r["inversions"], 0)
        self.assertEqual(r["unprotected_exchanges"], 1)      # still served below the client's priority

    def test_a_thread_below_the_server_is_not_an_inversion(self):
        r = inv.analyze(FIXED.replace("pid:300 tid:1 priority:20", "pid:300 tid:1 priority:5"))
        self.assertEqual(r["inversions"], 0)

    def test_min_us_drops_short_episodes(self):
        self.assertEqual(inv.analyze(FIXED, min_us=2001)["inversions"], 0)
        self.assertEqual(inv.analyze(FIXED, min_us=2000)["inversions"], 1)

    def test_send_blocked_client_and_unknown_sender(self):
        # The trace starts after the client was scheduled: no THRUNNING for it, so SND_MESSAGE has no
        # known sender. The THSEND state opens the exchange; the server is busy (READY, prio 10).
        t = """
0.000.010us CPU:00 THREAD:THREADY pid:200 tid:1 priority:10 policy:1
0.000.020us CPU:00 THREAD:THSEND pid:100 tid:1 priority:40 policy:1
0.000.030us CPU:00 THREAD:THRUNNING pid:300 tid:1 priority:20 policy:1
0.000.530us CPU:00 THREAD:THNANOSLEEP pid:300 tid:1 priority:20 policy:1
0.000.540us CPU:00 THREAD:THRUNNING pid:200 tid:1 priority:10 policy:1
0.000.550us CPU:00 COMM:REC_MESSAGE rcvid:0x00000007 pid:100
0.000.555us CPU:00 THREAD:THREPLY pid:100 tid:1 priority:40 policy:1
0.000.560us CPU:00 COMM:REPLY_MESSAGE tid:1 pid:100
"""
        r = inv.analyze(t)
        self.assertEqual(r["inversions"], 1)
        self.assertEqual(r["episodes"][0]["inversion_us"], 500)
        self.assertEqual(r["episodes"][0]["server"]["pid"], 200)

    def test_client_still_blocked_when_the_trace_ends(self):
        # First exchange teaches which thread serves rcvid 7; the second never gets its reply.
        tail = """
0.004.000us CPU:00 COMM:SND_MESSAGE rcvid:0x00000007 pid:200
0.004.010us CPU:00 THREAD:THREADY pid:200 tid:1 priority:10 policy:1
0.004.020us CPU:00 THREAD:THREPLY pid:100 tid:1 priority:40 policy:1
0.004.030us CPU:00 THREAD:THRUNNING pid:300 tid:1 priority:20 policy:1
0.009.030us CPU:00 THREAD:THREADY pid:300 tid:1 priority:20 policy:1
"""
        r = inv.analyze(FIXED + "0.003.200us CPU:00 THREAD:THRECEIVE pid:200 tid:1 priority:10 policy:1\n" + tail)
        self.assertEqual((r["exchanges"], r["open_exchanges"], r["inversions"]), (1, 1, 2))
        e = r["episodes"][1]
        self.assertTrue(e["open"])
        self.assertEqual(e["inversion_us"], 5000)

    def test_smp_other_cpu_counts_while_the_server_is_ready(self):
        t = FIXED.replace("0.001.040us CPU:00 THREAD:THRUNNING pid:300", "0.001.040us CPU:01 THREAD:THRUNNING pid:300") \
                 .replace("0.003.040us CPU:00 THREAD:THNANOSLEEP pid:300", "0.003.040us CPU:01 THREAD:THNANOSLEEP pid:300")
        self.assertEqual(inv.analyze(t)["episodes"][0]["inversion_us"], 2000)

    def test_default_traceprinter_layout_with_clock_cycles(self):
        # 1 cycle = 1 us at 1 MHz. Layout written from the documented traceprinter default output.
        lines = ["TRACEPRINTER version 1.02", "  TRACE_CYCLES_PER_SEC:: 1000000",
                 "t:0x00000000 CPU:00 CONTROL :TIME msb:0x00000000, lsb(offset):0x00000000"]
        for line in FIXED.strip().splitlines():
            stamp, rest = line.split(" ", 1)
            s, ms, us = stamp[:-2].split(".")
            cyc = int(s) * 1_000_000 + int(ms) * 1000 + int(us)
            cls, ev = rest.split(" ", 2)[1].split(":")
            lines.append(f"t:0x{cyc:08x} CPU:00 {cls:<8}:{ev:<13} {rest.split(' ', 2)[2]}")
        r = inv.analyze("\n".join(lines))
        self.assertEqual(r["inversions"], 1)
        self.assertEqual(r["episodes"][0]["inversion_us"], 2000)
        self.assertIn("cycles", r["format"])
        with self.assertRaises(inv.TraceError):              # no header and no --cycles-per-sec
            inv.analyze("\n".join(lines[2:]))
        self.assertEqual(inv.analyze("\n".join(lines[2:]), cycles_per_sec=2_000_000)["episodes"][0]["inversion_us"], 1000)

    def test_not_a_trace(self):
        with self.assertRaises(inv.TraceError):
            inv.analyze("hello\nworld\n")

    def test_timeline_and_report(self):
        r = inv.analyze(FIXED, timeline=True)
        lanes = {(t["pid"], t["role"]) for t in r["timeline"]["threads"]}
        self.assertEqual(lanes, {(100, "client"), (200, "server"), (300, "preemptor")})
        hog = next(t for t in r["timeline"]["threads"] if t["pid"] == 300)
        self.assertIn([1040, 3040, "RUNNING", 20], hog["segs"])
        r["trace"] = "x.txt"
        text = inv.report(r)
        self.assertIn("1 priority inversion episode(s)", text)
        self.assertIn("fix: server channel lacks priority inheritance", text)
        json.dumps(r)                                        # JSON-serialisable

    def test_gate(self):
        bad, good = inv.analyze(FIXED), inv.analyze(INHERIT)
        self.assertFalse(inv.gate(bad, 0)[0])
        self.assertTrue(inv.gate(bad, 1)[0])
        self.assertTrue(inv.gate(good, 0)[0])
        ok, lines = inv.gate(inv.analyze("0.000.100us CPU:00 THREAD:THRUNNING pid:1 tid:1 priority:10 policy:1"), 0)
        self.assertFalse(ok)                                 # no exchange: an empty trace must not pass
        self.assertIn("proves nothing", lines[0])


class SystemWideHelpers(unittest.TestCase):
    def test_out_of_order_cpu_events_never_count_past_the_reply(self):
        # CPU 1's buffer is printed after CPU 0's: its THNANOSLEEP is stamped after the reply. The episode
        # must still end at the reply (regression: inverted time once exceeded the send-to-reply time).
        t = FIXED.replace("0.001.040us CPU:00 THREAD:THRUNNING pid:300", "0.001.040us CPU:01 THREAD:THRUNNING pid:300") \
                 .replace("0.003.040us CPU:00 THREAD:THNANOSLEEP pid:300", "0.003.500us CPU:01 THREAD:THNANOSLEEP pid:300")
        e = inv.analyze(t)["episodes"][0]
        self.assertLessEqual(e["inversion_us"], e["blocked_us"])
        self.assertLessEqual(e["inversion_end_us"], e["end_us"])

    def test_pidin_names_and_summary(self):
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
            f.write("     pid name     prio\n     100 /tmp/ctl 40r\n     200 proc/boot/srv 10r\n"
                    "     300 system/bin/io-sock 21r\n")
        names = inv.load_pidin_names(f.name)
        self.assertEqual(names, {100: "ctl", 200: "srv", 300: "io-sock"})
        r = inv.apply_names(inv.analyze(FIXED + FIXED.replace("0.00", "0.01")), names)
        g = inv.summarize(r)
        self.assertEqual(len(g), 1)                          # two episodes, one client/server pattern
        self.assertEqual((g[0]["episodes"], g[0]["inversion_us"]), (2, 4000))
        self.assertEqual([(q["name"], q["episodes"]) for q in g[0]["preemptors"]], [("io-sock", 2)])
        txt = inv.report_summary(r)
        self.assertIn("1 pattern(s) in 2 process(es)", txt)
        self.assertIn("ctl pid 100 tid 1 prio 40  blocked on  srv pid 200 tid 1 prio 10", txt)
        self.assertIn("above priority 20.", txt)
        self.assertIn("no priority inversion found", inv.report_summary(inv.analyze(INHERIT)))


class SystemWideTraces(unittest.TestCase):
    """Unfiltered, system-wide QNX 8.0 traces (docs/evidence/systemwide/, scripts/systrace.py)."""
    D = EVID / "systemwide"

    def test_stock_system_has_no_inversion(self):
        r = inv.analyze_file(str(self.D / "system-stock.txt.gz"))
        self.assertGreater(r["exchanges"], 5000)             # stock QNX services talking to each other
        self.assertGreater(r["mutex_waits"], 50)
        self.assertEqual((r["inversions"], r["unprotected_exchanges"], r["unprotected_mutex_waits"]), (0, 0, 0))

    def test_mixed_system_finds_only_the_fixed_priority_channel(self):
        r = inv.analyze_file(str(self.D / "system-mixed.txt.gz"))
        names = inv.load_pidin_names(str(self.D / "system-mixed.pidin.txt"))
        inv.apply_names(r, names)
        self.assertGreater(r["exchanges"], 5000)
        self.assertGreater(r["inversions"], 100)
        g = inv.summarize(r)
        self.assertEqual(len(g), 1)                          # every episode is the qnx-pulse client/server pair
        self.assertEqual((g[0]["client"]["name"], g[0]["client"]["priority"], g[0]["server"]["priority"]),
                         ("qnx-pulse", 40, 10))
        pre = {q["name"] for q in g[0]["preemptors"]}
        self.assertIn("qnx-pulse", pre)                      # its own prio-20 hog ...
        self.assertIn("io-sock", pre)                        # ... and stock prio-21 system threads
        for e in r["episodes"]:
            self.assertLessEqual(e["inversion_us"], e["blocked_us"] + 1e-6)

    def test_impact_figures_in_submission_are_reproducible(self):
        """The figures quoted in SUBMISSION.md "Impact" and docs/IMPACT.md come from these two traces."""
        s = inv.analyze_file(str(self.D / "system-stock.txt.gz"))
        self.assertEqual((s["exchanges"], s["mutex_waits"], s["inversions"]), (8057, 80, 0))
        m = inv.analyze_file(str(self.D / "system-mixed.txt.gz"))
        self.assertEqual((m["exchanges"], m["mutex_waits"], m["inversions"]), (9372, 98, 446))
        self.assertAlmostEqual(m["total_inversion_us"] / 1000, 2871.87, delta=0.01)
        self.assertAlmostEqual(m["worst_inversion_us"] / 1000, 18.37, delta=0.01)
        # worst single episode is longer than one 10 ms period of a 100 Hz ros2_control loop (emulated time)
        self.assertGreater(m["worst_inversion_us"], 10_000)

    def test_cli_summary(self):
        p = subprocess.run([sys.executable, "-m", "pulseviz", "inversions", str(self.D / "system-mixed.txt.gz"),
                            "--summary", "--pidin", str(self.D / "system-mixed.pidin.txt")],
                           cwd=HOST, capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("1 pattern(s) in 1 process(es)", p.stdout)
        self.assertIn("io-sock pid", p.stdout)


class CommittedTraces(unittest.TestCase):
    """Kernel traces captured on QNX 8.0 (docs/evidence/trace-*.txt)."""

    def test_inheriting_traces_have_no_inversion(self):
        for name in ("trace-1-first-boost.txt", "trace-2-inherit-load.txt"):
            r = inv.analyze_file(str(EVID / name))
            self.assertEqual((r["exchanges"], r["inversions"], r["unprotected_exchanges"], r["unresolved_exchanges"]),
                             (2, 0, 0, 0), name)

    def test_fixed_priority_trace_has_two_episodes(self):
        r = inv.analyze_file(str(EVID / "trace-3-fixed-load.txt"))
        self.assertEqual((r["exchanges"], r["inversions"], r["unprotected_exchanges"]), (2, 2, 2))
        a, b = r["episodes"]
        self.assertEqual((a["start"], a["inversion_us"], a["blocked_us"]), ("0.093.006us", 215, 4188))
        self.assertEqual((b["start"], b["inversion_us"], b["blocked_us"]), ("0.144.980us", 5637, 5812))
        self.assertGreater(a["unseen_us"], 3000)             # filtered dump: most of that wait has no visible owner
        self.assertIn("looks filtered", a["hint"])
        for e in (a, b):
            self.assertEqual((e["client"]["tid"], e["server"]["tid"], e["preemptors"][0]["tid"]), (5, 3, 4))
            self.assertEqual((e["client"]["priority"], e["server"]["priority"], e["preemptors"][0]["priority"]),
                             (40, 10, 20))

    def test_cli_and_gate(self):
        def run(*args):
            return subprocess.run([sys.executable, "-m", "pulseviz", *args], cwd=HOST, capture_output=True, text=True)
        fixed, inherit = str(EVID / "trace-3-fixed-load.txt"), str(EVID / "trace-2-inherit-load.txt")
        p = run("inversions", fixed, "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(p.stdout)["inversions"], 2)
        self.assertIn("no priority inversion found", run("inversions", inherit).stdout)
        p = run("gate", "--trace", inherit, "--max-inversions", "0")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertTrue(p.stdout.startswith("PASS"))
        p = run("gate", "--trace", fixed, "--max-inversions", "0")
        self.assertEqual(p.returncode, 1)
        self.assertTrue(p.stdout.startswith("FAIL"))
        self.assertEqual(run("inversions", str(ROOT / "LICENSE")).returncode, 2)

    def test_web_api(self):
        from http.server import ThreadingHTTPServer
        from pulseviz.web import make_handler
        src = SimSource(seed=1)
        wait_first(src, 5)
        trace = inv.analyze_file(str(EVID / "trace-3-fixed-load.txt"), timeline=True)
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(src, trace=trace))
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        try:
            with urllib.request.urlopen(base + "/api/inversions") as r:
                j = json.load(r)
            self.assertEqual(j["inversions"], 2)
            self.assertEqual(len(j["timeline"]["threads"]), 4)
            body = (EVID / "trace-2-inherit-load.txt").read_bytes()
            with urllib.request.urlopen(urllib.request.Request(base + "/api/inversions", data=body)) as r:
                j = json.load(r)
            self.assertEqual((j["inversions"], j["exchanges"]), (0, 2))
            with self.assertRaises(urllib.error.HTTPError) as cm:
                urllib.request.urlopen(urllib.request.Request(base + "/api/inversions", data=b"not a trace"))
            self.assertEqual(cm.exception.code, 400)
            with urllib.request.urlopen(base + "/") as r:
                self.assertIn("Inversions in this trace", r.read().decode())
        finally:
            httpd.shutdown()
            httpd.server_close()
            src.close()


if __name__ == "__main__":
    unittest.main()
