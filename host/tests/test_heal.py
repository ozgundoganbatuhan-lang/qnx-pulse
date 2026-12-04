"""Self-healing supervisor: simulator end to end, the committed QNX recording (watch only), edge cases."""
import json
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path

HOST = Path(__file__).resolve().parents[1]
ROOT = HOST.parent
sys.path.insert(0, str(HOST))

from pulseviz import heal, model  # noqa: E402
from pulseviz.sim import Simulator  # noqa: E402
from pulseviz.sources import SimSource, wait_first  # noqa: E402

REC = ROOT / "docs" / "runs" / "run-20261204-tcg-1proc-1.jsonl"


def snap_of(sim):
    return model.parse_snapshot(json.loads(json.dumps(sim.snapshot())))


def drive(sim, healer, steps, dt=0.5):
    out = []
    for _ in range(steps):
        sim.step(dt)
        ev = healer.observe(snap_of(sim))
        if ev is not None:
            out.append((ev["status"], ev))
    return out


class WindowMath(unittest.TestCase):
    def test_delta_is_the_new_samples_only(self):
        h = model.Hist()
        for _ in range(100):
            h.add(1000)
        before = dict(h.buckets)
        for _ in range(50):
            h.add(1_000_000)
        d = heal.delta(before, h)
        self.assertEqual(d.n, 50)
        self.assertGreaterEqual(d.pct(0.5), 1_000_000)
        self.assertLessEqual(d.pct(0.5), 1_125_000)
        w = model.Hist()
        heal.merge(w, d)
        heal.merge(w, d)
        self.assertEqual(w.n, 100)


class Supervisor(unittest.TestCase):
    def test_detects_mitigates_and_proves_on_the_simulator(self):
        sim = Simulator(seed=3)
        sent = []

        def send(cmd):
            sent.append(cmd)
            return sim.control(cmd)

        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "heal.jsonl"
            h = heal.Healer(send, log=str(log), clock=lambda: 1_800_000_000.0)
            sim.control("load on")
            self.assertEqual(drive(sim, h, 4), [])                 # inherit/load: nothing to heal
            self.assertEqual(sent, [])
            sim.control("mode fixed")
            events = drive(sim, h, 12)
            self.assertEqual([s for s, _ in events], ["verifying", "healed"])
            self.assertEqual(sent, [heal.MITIGATION])
            ev = events[-1][1]
            self.assertEqual(sim.cfg["mode"], "inherit")
            self.assertTrue(ev["applied"] and ev["simulated"])
            self.assertEqual(ev["pattern"]["scenario"], "fixed/load")
            self.assertGreaterEqual(ev["before"]["n"], 200)
            self.assertGreaterEqual(ev["after"]["n"], 200)
            self.assertGreater(ev["before"]["p50_ns"], 100 * ev["after"]["p50_ns"])
            self.assertGreater(ev["improvement_p50"], 100)
            self.assertLess(ev["detected_uptime_s"], ev["verified_uptime_s"])
            self.assertTrue(ev["detected_at"].startswith("2027-01-15T08:00:00"))
            logged = [json.loads(l) for l in log.read_text().splitlines()]
            self.assertEqual([e["status"] for e in logged], ["healed"])
            self.assertNotIn("_scen_since", logged[0])
            self.assertEqual(h.state, "healed")
            marks = [p for p in h.series if p[1] == heal.FIXED_LOAD]
            self.assertTrue(marks and h.series[-1][1] == heal.INHERIT_LOAD)
            json.dumps(heal.public_status(h))
            self.assertIn("p50 improved", heal.format_event(ev))

    def test_no_action_without_measurable_inversion(self):
        sim = Simulator(seed=5)
        sent = []
        h = heal.Healer(lambda c: (sent.append(c), (True, "ok"))[1])
        sim.control("load on")
        drive(sim, h, 4)
        sim.control("mode fixed; duty 1")                          # the hog spins 1% of the time: median untouched
        self.assertEqual(drive(sim, h, 6), [])
        self.assertEqual(sent, [])
        self.assertIn("no action", h.note)

    def test_fixed_channel_without_load_is_left_alone(self):
        sim = Simulator(seed=5)
        h = heal.Healer(lambda c: self.fail("must not send"))
        sim.control("mode fixed")
        self.assertEqual(drive(sim, h, 6), [])

    def test_failed_ctl_and_heal_limit(self):
        sim = Simulator(seed=6)
        h = heal.Healer(lambda c: (False, "not connected"))
        sim.control("mode fixed; load on")
        events = drive(sim, h, 4)
        self.assertEqual([s for s, _ in events][:1], ["failed"])
        self.assertFalse(events[0][1]["applied"])

        sim = Simulator(seed=6)
        h = heal.Healer(sim.control, max_heals=1)
        sim.control("mode fixed; load on")
        self.assertEqual([s for s, _ in drive(sim, h, 8)], ["verifying", "healed"])
        sim.control("mode fixed")                                  # the operator insists
        self.assertEqual(drive(sim, h, 8), [])
        self.assertIn("not fighting", h.note)
        self.assertEqual(sim.cfg["mode"], "fixed")

    def test_mitigation_that_does_not_take_effect_times_out(self):
        sim = Simulator(seed=7)
        h = heal.Healer(lambda c: (True, "ok"), verify_timeout_s=3.0)   # acknowledged but ignored
        sim.control("mode fixed; load on")
        statuses = [s for s, _ in drive(sim, h, 16)]
        self.assertEqual(statuses[:2], ["verifying", "failed"])

    def test_watch_only_on_the_committed_qnx_recording(self):
        h = heal.Healer(None)                                      # no send function: watch only
        events = []
        for line in REC.read_text().splitlines():
            if line.startswith("{"):
                ev = h.observe(model.parse_snapshot(json.loads(line)))
                if ev is not None:
                    events.append(ev)
        self.assertGreaterEqual(len(events), 2)                    # the sweep enters fixed/load more than once
        for ev in events:
            self.assertEqual((ev["status"], ev["applied"], ev["after"]), ("detected", False, None))
            self.assertFalse(ev["simulated"])
            self.assertGreaterEqual(ev["pattern"]["ratio_to_baseline"], 3)
        self.assertEqual(events[0]["target"], "qnxpulse")

    def test_committed_heal_events_from_the_qnx_target(self):
        """docs/evidence/heal-qnx-qemu-tcg.jsonl: the supervisor's own log from QNX 8.0 in QEMU."""
        events = [json.loads(l) for l in (ROOT / "docs/evidence/heal-qnx-qemu-tcg.jsonl").read_text().splitlines()]
        self.assertEqual(len(events), 3)
        for ev in events:
            self.assertEqual((ev["status"], ev["target"], ev["simulated"]), ("healed", "qnxpulse", False))
            self.assertGreaterEqual(ev["improvement_p50"], 3)
            self.assertGreaterEqual(min(ev["before"]["n"], ev["after"]["n"]), 200)


class Recommendation(unittest.TestCase):
    def test_file_and_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "srv.c").write_text(
                "/* uses _NTO_CHF_FIXED_PRIORITY */\n"
                "int main(void) {\n"
                "    // _NTO_CHF_FIXED_PRIORITY keeps it at 10\n"
                "    int chid = ChannelCreate(_NTO_CHF_FIXED_PRIORITY);\n"
                "}\n")
            (Path(tmp) / "notes.txt").write_text("_NTO_CHF_FIXED_PRIORITY\n")
            hits = heal.find_fixed_priority([tmp])
            self.assertEqual([(Path(h["file"]).name, h["line"]) for h in hits], [("srv.c", 4)])
            text = heal.recommend(hits, {"load": 20})
            self.assertIn("remove _NTO_CHF_FIXED_PRIORITY at", text)
            self.assertIn("srv.c line 4", text)

    def test_generic_hint_without_sources(self):
        text = heal.recommend([], {"load": 20})
        self.assertIn("Source not given", text)
        self.assertIn("above priority 20", text)

    def test_probe_sources_are_found_in_this_checkout(self):
        hits = heal.find_fixed_priority(heal.default_src_dirs())
        self.assertTrue(hits and all(h["file"].startswith("target/src/") for h in hits))
        for h in hits:                                             # every reported line really has the flag
            line = (ROOT / h["file"]).read_text().splitlines()[h["line"] - 1]
            self.assertIn("_NTO_CHF_FIXED_PRIORITY", line)


class Integration(unittest.TestCase):
    def test_cli_inject_and_heal_on_the_simulator(self):
        p = subprocess.run([sys.executable, "-m", "pulseviz", "heal", "--source", "sim", "--seed", "2",
                            "--inject", "--once", "--timeout", "40"], cwd=HOST, capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("[healed] (SIMULATED)", p.stdout)
        self.assertIn("code fix  : ChannelCreate flags: remove _NTO_CHF_FIXED_PRIORITY at target/src/probe.c", p.stdout)

    def test_web_snapshot_carries_the_heal_state(self):
        from http.server import ThreadingHTTPServer
        from pulseviz.web import make_handler, watch
        src = SimSource(seed=4)
        wait_first(src, 5)
        h = heal.Healer(src.send, min_samples=100, verify_samples=100)
        stop = threading.Event()
        threading.Thread(target=watch, args=(src, h, stop), daemon=True).start()
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(src, healer=h))
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        try:
            import time
            src.send("load on")
            time.sleep(1.2)
            src.send("mode fixed")
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                with urllib.request.urlopen(base + "/api/snapshot") as r:
                    j = json.load(r)
                if j["heal"]["events"] and j["heal"]["events"][-1]["status"] == "healed":
                    break
                time.sleep(0.2)
            ev = j["heal"]["events"][-1]
            self.assertEqual(ev["status"], "healed")
            self.assertTrue(j["heal"]["armed"])
            self.assertEqual(j["snapshot"]["cfg"]["mode"], "inherit")
            self.assertTrue(j["heal"]["series"])
            with urllib.request.urlopen(base + "/") as r:
                self.assertIn("Self-healing", r.read().decode())
        finally:
            stop.set()
            httpd.shutdown()
            httpd.server_close()
            src.close()


if __name__ == "__main__":
    unittest.main()
