"""Local web dashboard (stdlib http.server, no dependencies).

GET  /                 dashboard
GET  /api/snapshot     latest snapshot + findings + source status
POST /api/ctl          {"cmd": "mode fixed"} -> {"ok": true, "msg": "ok"}
POST /api/explain      -> {"ai": bool, "text": "..."}  (Claude, or the rule-based
                       findings when no SDK/credential is available)
"""
from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import ai
from .diagnose import diagnose
from .model import strip_parsed
from .sources import Source

STATIC = Path(__file__).with_name("static")


def make_handler(src: Source, explain=ai.explain):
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
                return self._send(200, json.dumps(body).encode(), "application/json")
            self._send(404, b"not found", "text/plain")

        def do_POST(self):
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


def run_web(src: Source, host: str = "127.0.0.1", port: int = 8731) -> None:
    httpd = ThreadingHTTPServer((host, port), make_handler(src))
    print(f"pulseviz dashboard: http://{host}:{port}/   ({src.status})  Ctrl-C to stop")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
