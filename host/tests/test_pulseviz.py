import json
import socket
import subprocess
import sys
import threading
import time
import unittest
import urllib.request
from pathlib import Path

HOST = Path(__file__).resolve().parents[1]
ROOT = HOST.parent
sys.path.insert(0, str(HOST))

from pulseviz import model  # noqa: E402
from pulseviz.diagnose import diagnose  # noqa: E402
from pulseviz import ai  # noqa: E402
from pulseviz.gate import check, check_ratio  # noqa: E402
from pulseviz.sim import Simulator  # noqa: E402
from pulseviz.sources import FileSource, SimSource, TcpSource, wait_first  # noqa: E402


def swept_snapshot(seed=7):
    sim = Simulator(seed=seed)
    for fixed in (False, True):
        for load in ("off", "on"):
            sim.control(f"mode {'fixed' if fixed else 'inherit'}; load {load}")
            for _ in range(10):
                sim.step(0.1)
    return model.parse_snapshot(json.loads(json.dumps(sim.snapshot())))


class BucketMath(unittest.TestCase):
    def test_known_indices(self):
        # same vectors as target/tests/test_core.c
        for ns, idx in ((0, 0), (31, 0), (32, 1), (35, 1), (36, 2), (63, 8), (64, 9)):
            self.assertEqual(model.bucket_index(ns), idx, ns)
        self.assertEqual(model.bucket_index(2**64 - 1), model.NBUCKETS - 1)

    def test_contiguous(self):
        for i in range(1, model.NBUCKETS - 1):
            self.assertEqual(model.bucket_upper(i), model.bucket_lower(i + 1))
            self.assertEqual(model.bucket_index(model.bucket_lower(i)), i)
            self.assertEqual(model.bucket_index(model.bucket_upper(i) - 1), i)

    def test_percentile_conservative(self):
        h = model.Hist()
        for i in range(1, 1001):
            h.add(i * 1000)
        self.assertGreaterEqual(h.pct(0.5), 500_000)
        self.assertLessEqual(h.pct(0.5), 500_000 * 9 // 8 + 1)
        self.assertEqual(h.pct(1.0), 1_000_000)

    def test_durations(self):
        self.assertEqual(model.parse_duration("50us"), 50_000)
        self.assertEqual(model.parse_duration("2ms"), 2_000_000)
        self.assertEqual(model.parse_duration("1500"), 1500)
        with self.assertRaises(ValueError):
            model.parse_duration("fast")


class CrossCheck(unittest.TestCase):
    """The JSON the C code renders must parse and agree with model.py."""

    def setUp(self):
        exe = ROOT / "target/build/host/test_core"
        if not exe.exists():
            r = subprocess.run(["make", "-C", str(ROOT / "target"), "build/host/test_core"],
                               capture_output=True, text=True)
            if r.returncode != 0:
                self.skipTest("no host C compiler: " + r.stderr[-200:])
        self.obj = json.loads(subprocess.check_output([str(exe), "--json"], text=True))

    def test_parse_and_recompute(self):
        snap = model.parse_snapshot(self.obj)
        for i, sc in enumerate(self.obj["scen"]):
            for m in model.METRICS:
                h, raw = snap["H"][i][m], sc[m]
                self.assertEqual(sum(h.buckets.values()), raw["n"])
                for key, p in (("p50", .5), ("p90", .9), ("p99", .99), ("p999", .999)):
                    self.assertEqual(h.pct(p), raw[key], f"{sc['id']} {m} {key}")
        self.assertEqual(model.verdict(snap["H"]).split(":")[0], self.obj["verdict"].split(":")[0])
        self.assertEqual(self.obj["host"], 'unit"test')


class SimAndDiagnosis(unittest.TestCase):
    def test_inversion_detected(self):
        snap = swept_snapshot()
        self.assertTrue(snap["verdict"].startswith("PRIORITY INVERSION"))
        sev = {f.severity for f in diagnose(snap)}
        self.assertIn("critical", sev)

    def test_ctl_grammar_matches_c(self):
        sim = Simulator(seed=1)
        self.assertEqual(sim.control("mode fixed; load on; duty 50"), (True, "ok"))
        self.assertEqual(sim.cfg["duty"], 50)
        ok, _ = sim.control("rate 10; duty 100")        # atomic batch
        self.assertFalse(ok)
        self.assertEqual(sim.cfg["duty"], 50)
        self.assertFalse(sim.control("size 0")[0])
        self.assertFalse(sim.control("bogus")[0])

    def test_gate(self):
        snap = swept_snapshot()
        ok, lines = check(snap, "inherit/load", "ipc", {"p99": "100us"}, 100)
        self.assertTrue(ok, lines)
        ok, lines = check(snap, "fixed/load", "ipc", {"p99": "100us"}, 100)
        self.assertFalse(ok, lines)


    def test_ratio_gate(self):
        snap = swept_snapshot()
        # inheritance: load must not move the median
        ok, lines = check_ratio(snap, "inherit/load:inherit/idle", "ipc", {"p50": "2"}, 100)
        self.assertTrue(ok, lines)
        self.assertIn("inherit/load / inherit/idle", lines[0])
        # the fixed-priority channel is far slower than the inheriting one under load
        ok, lines = check_ratio(snap, "fixed/load:inherit/load", "ipc", {"p50": "2x", "p99": "2"}, 100)
        self.assertFalse(ok, lines)
        self.assertTrue(all(l.startswith("FAIL") for l in lines[:2]), lines)

    def test_ratio_gate_rejects_bad_input(self):
        snap = swept_snapshot()
        self.assertFalse(check_ratio(snap, "inherit/load", "ipc", {"p50": "2"}, 100)[0])
        self.assertFalse(check_ratio(snap, "inherit/load:nope", "ipc", {"p50": "2"}, 100)[0])
        self.assertFalse(check_ratio(snap, "inherit/load:inherit/idle", "ipc", {"p50": "fast"}, 100)[0])
        self.assertFalse(check_ratio(snap, "inherit/load:inherit/idle", "ipc", {}, 100)[0])
        ok, lines = check_ratio(snap, "inherit/load:inherit/idle", "ipc", {"p50": "2"}, 10**9)
        self.assertFalse(ok)
        self.assertIn("samples", lines[0])

    def test_ratio_gate_cli_on_committed_recording(self):
        rec = sorted((ROOT / "docs/runs").glob("run-*-1proc-1.json"))
        if not rec:
            self.skipTest("no committed recording")
        base = [sys.executable, "-m", "pulseviz", "gate", "--source", f"file:{rec[0]}",
                "--min-samples", "500"]
        good = subprocess.run(base + ["--max-ratio", "inherit/load:inherit/idle", "--p50", "2"],
                              cwd=HOST, capture_output=True, text=True)
        self.assertEqual(good.returncode, 0, good.stdout + good.stderr)
        bad = subprocess.run(base + ["--max-ratio", "fixed/load:inherit/load", "--p50", "2"],
                             cwd=HOST, capture_output=True, text=True)
        self.assertEqual(bad.returncode, 1, bad.stdout + bad.stderr)


class _Block:
    type = "text"

    def __init__(self, text):
        self.text = text


class _FakeClient:
    """Stands in for anthropic.Anthropic(): records the request, returns canned text."""

    def __init__(self, text="The fixed-priority server waits behind the hog.", stop="end_turn", exc=None):
        self.calls, self._text, self._stop, self._exc = [], text, stop, exc
        self.beta = self
        self.messages = self

    def create(self, **kw):
        self.calls.append(kw)
        if self._exc:
            raise self._exc
        return type("Resp", (), {"stop_reason": self._stop, "content": [_Block(self._text)]})()


class Explain(unittest.TestCase):
    def test_sends_only_aggregates_and_returns_text(self):
        snap = swept_snapshot()
        snap["host"] = "secret-hostname"
        fake = _FakeClient()
        self.assertEqual(ai.explain(snap, client=fake), "The fixed-priority server waits behind the hog.")
        call = fake.calls[0]
        self.assertEqual(call["model"], ai.MODEL)
        payload = call["messages"][0]["content"]
        self.assertNotIn("secret-hostname", payload)
        body = json.loads(payload)
        self.assertIn("fixed/load", body["latency_ns"])
        self.assertNotIn("b", body["latency_ns"]["fixed/load"]["ipc"])     # no raw histograms
        self.assertTrue(body["rule_findings"])

    def test_falls_back_to_rule_findings(self):
        snap = swept_snapshot()
        for fake in (_FakeClient(exc=RuntimeError("no key")), _FakeClient(stop="refusal"), _FakeClient(text="")):
            out = ai.explain(snap, client=fake)
            self.assertTrue(out.startswith(ai.UNAVAILABLE), out)
            self.assertIn("Priority inversion", out)

    def test_web_explain_endpoint(self):
        from http.server import ThreadingHTTPServer
        from pulseviz.web import make_handler
        src = SimSource(seed=4)
        wait_first(src, 5)
        for fake, is_ai in ((_FakeClient(text="AI says hello"), True), (_FakeClient(exc=RuntimeError("x")), False)):
            httpd = ThreadingHTTPServer(("127.0.0.1", 0),
                                        make_handler(src, explain=lambda s, f=fake: ai.explain(s, client=f)))
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            try:
                req = urllib.request.Request(f"http://127.0.0.1:{httpd.server_address[1]}/api/explain",
                                             data=b"{}", method="POST")
                with urllib.request.urlopen(req) as r:
                    j = json.load(r)
                self.assertEqual(j["ai"], is_ai)
                self.assertTrue(j["text"])
            finally:
                httpd.shutdown()
                httpd.server_close()
        src.close()


class Sources(unittest.TestCase):
    def test_file_source_is_readonly(self):
        import tempfile
        snap = swept_snapshot()
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            f.write(json.dumps(model.strip_parsed(snap)))
        src = FileSource(f.name)
        self.assertTrue(src.readonly)
        self.assertEqual(src.send("rate 100")[0], False)
        sim = SimSource(seed=1)
        self.assertFalse(sim.readonly)
        sim.close()

    def test_file_roundtrip(self):
        import tempfile
        snap = swept_snapshot()
        with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False) as f:
            f.write(json.dumps(model.strip_parsed(snap)) + "\n")
        src = FileSource(f.name)
        self.assertEqual(src.latest()["verdict"], snap["verdict"])

    def test_recording_is_judged_by_its_last_frame(self):
        import tempfile
        first, final = swept_snapshot(), swept_snapshot()
        first["uptime_s"], final["uptime_s"] = 1.0, 99.0
        with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False) as f:
            for snap in (first, final):
                f.write(json.dumps(model.strip_parsed(snap)) + "\n")
        src = FileSource(f.name)
        self.assertEqual(src.latest()["uptime_s"], 1.0)
        self.assertEqual(src.final()["uptime_s"], 99.0)
        src.close()

    def test_tcp_protocol_against_sim_server(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        proc = subprocess.Popen([sys.executable, "-m", "pulseviz", "sim-server", "--port", str(port),
                                 "--seed", "3"], cwd=HOST, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        src = None
        try:
            # The sim server can take several seconds to start on a cold machine:
            # poll the port until it accepts connections instead of a fixed sleep.
            deadline = time.monotonic() + 15
            while True:
                if proc.poll() is not None:
                    self.fail(f"sim-server exited early (rc={proc.returncode})")
                try:
                    socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
                    break
                except OSError:
                    if time.monotonic() > deadline:
                        self.fail("sim-server did not open its port within 15 s")
                    time.sleep(0.1)
            src = TcpSource("127.0.0.1", port)
            self.assertIsNotNone(wait_first(src, 10))
            ok, msg = src.send("mode fixed")
            self.assertTrue(ok, msg)
            self.assertFalse(src.send("rm -rf /")[0])      # rejected client-side
            deadline = time.monotonic() + 5
            while src.latest()["cfg"]["mode"] != "fixed" and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertEqual(src.latest()["cfg"]["mode"], "fixed")
        finally:
            if src is not None:
                src.close()
            proc.kill()
            proc.communicate(timeout=10)

    def test_web_api(self):
        from http.server import ThreadingHTTPServer
        from pulseviz.web import make_handler
        src = SimSource(seed=4)
        wait_first(src, 5)
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(src))
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        try:
            with urllib.request.urlopen(base + "/api/snapshot") as r:
                j = json.load(r)
            self.assertEqual(j["snapshot"]["src"], "sim")
            req = urllib.request.Request(base + "/api/ctl", data=b'{"cmd":"load on"}',
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req) as r:
                self.assertTrue(json.load(r)["ok"])
            with urllib.request.urlopen(base + "/") as r:
                html = r.read().decode()
            self.assertIn("qnx-pulse", html)
        finally:
            httpd.shutdown()
            httpd.server_close()
            src.close()


if __name__ == "__main__":
    unittest.main()
