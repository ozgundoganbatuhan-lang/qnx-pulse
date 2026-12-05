"""Local web dashboard (stdlib http.server, no dependencies).

GET  /                 dashboard
GET  /api/snapshot     latest snapshot + findings + source status + self-healing state ("heal")
POST /api/ctl          {"cmd": "mode fixed"} -> {"ok": true, "msg": "ok"}
GET  /api/inversions   analysis of the trace given with --trace (or {"trace": null})
GET  /api/fix          report of `pulseviz fix` given with --fix (or {"fix": null})
POST /api/inversions   body = traceprinter text dump -> the same analysis for that text
POST /api/explain      -> {"ai": bool, "text": "..."}  (Claude, or the rule-based
                       findings when no SDK/credential is available)
"""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import ai, inversions
from .diagnose import diagnose
from .model import strip_parsed
from .sources import Source

STATIC = Path(__file__).with_name("static")


MAX_TRACE_BYTES = 32 * 1024 * 1024


def make_handler(src: Source, explain=ai.explain, trace: dict | None = None, healer=None, fix: dict | None = None):
    class Handler(BaseHTTPRequestHandler):
        server_version = "pulseviz"

        def log_message(self, fmt, *args):  # quiet
            pass

        def _send(self, code: int, body: bytes, ctype: str):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path in ("/", "/index.html"):
                return self._send(200, (STATIC / "index.html").read_bytes(), "text/html; charset=utf-8")
            if self.path == "/api/snapshot":
                snap = src.latest()
                body = {"status": src.status, "readonly": src.readonly, "snapshot": None, "findings": []}
                if snap:
                    body["snapshot"] = strip_parsed(snap)
                    body["findings"] = [f.as_dict() for f in diagnose(snap)]
                if healer is not None:
                    from .heal import public_status
                    body["heal"] = public_status(healer)
                return self._send(200, json.dumps(body).encode(), "application/json")
            if self.path == "/api/inversions":
                return self._send(200, json.dumps(trace or {"trace": None}).encode(), "application/json")
            if self.path == "/api/fix":
                return self._send(200, json.dumps(fix or {"fix": None}).encode(), "application/json")
            self._send(404, b"not found", "text/plain")

        def _inversions(self):
            try:
                n = int(self.headers.get("Content-Length", 0) or 0)
            except ValueError:
                n = -1
            if n <= 0 or n > MAX_TRACE_BYTES:
                msg = "empty request" if n == 0 else f"trace too large (limit {MAX_TRACE_BYTES >> 20} MB)"
                return self._send(413 if n > 0 else 400, json.dumps({"error": msg}).encode(), "application/json")
            text = self.rfile.read(n).decode("utf-8", "replace")
            try:
                res = inversions.analyze(text, timeline=True)
            except inversions.TraceError as e:
                return self._send(400, json.dumps({"error": str(e)}).encode(), "application/json")
            res["trace"] = "uploaded trace"
            self._send(200, json.dumps(res).encode(), "application/json")

        def do_POST(self):
            if self.path == "/api/inversions":
                return self._inversions()
            if self.path == "/api/explain":
                snap = src.latest()
                if not snap:
                    return self._send(200, b'{"ai":false,"text":"No data yet."}', "application/json")
                text = explain(snap)
                body = {"ai": not text.startswith(ai.UNAVAILABLE), "text": text}
                return self._send(200, json.dumps(body).encode(), "application/json")
            if self.path != "/api/ctl":
                return self._send(404, b"not found", "text/plain")
            n = min(int(self.headers.get("Content-Length", 0) or 0), 1024)
            try:
                cmd = str(json.loads(self.rfile.read(n) or b"{}").get("cmd", ""))
            except ValueError:
                return self._send(400, b'{"ok":false,"msg":"bad json"}', "application/json")
            ok, msg = src.send(cmd)
            self._send(200, json.dumps({"ok": ok, "msg": msg}).encode(), "application/json")

    return Handler


def watch(src: Source, healer, stop: threading.Event) -> None:
    """Feed every new snapshot to the self-healing supervisor."""
    seen = None
    while not stop.wait(0.05):
        snap = src.latest()
        if snap is not None and snap is not seen:
            seen = snap
            try:
                healer.observe(snap)
            except Exception as e:          # the dashboard must survive a supervisor bug
                healer.note = f"supervisor error: {e}"


def run_web(src: Source, host: str = "127.0.0.1", port: int = 8731, trace: dict | None = None,
            healer=None, fix: dict | None = None) -> None:
    stop = threading.Event()
    if healer is not None:
        threading.Thread(target=watch, args=(src, healer, stop), daemon=True).start()
    httpd = ThreadingHTTPServer((host, port), make_handler(src, trace=trace, healer=healer, fix=fix))
    print(f"pulseviz dashboard: http://{host}:{port}/   ({src.status})  Ctrl-C to stop")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        httpd.server_close()
