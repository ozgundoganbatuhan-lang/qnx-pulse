#!/usr/bin/env python3
"""Tiny file drop for the QEMU target, run INSIDE the qnx-target container.

The QNX image's sshd crashes under TCG, so `pulseviz fix --target qemu` moves
files with the target's own curl instead:
  target -> GET  http://10.0.2.2:8088/<name>        (binary to run)
  target -> PUT  http://10.0.2.2:8088/<name>        (trace / output back)
QEMU's user-mode network maps 10.0.2.2 to this container. Only plain file
names inside the served directory are accepted; nothing listens on the Mac.

  docker exec -d qnx-target python3 /img/xfer/xfer-server.py /img/xfer 8088
"""
import os
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else ".")
PORT = int(sys.argv[2]) if len(sys.argv) > 2 else 8088
NAME = re.compile(r"^/([A-Za-z0-9_.-]{1,80})$")
MAX = 64 << 20


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _path(self):
        m = NAME.match(self.path)
        if not m or m[1].startswith("."):
            self.send_error(400, "bad name")
            return None
        return os.path.join(ROOT, m[1])

    def do_GET(self):
        p = self._path()
        if not p:
            return
        if not os.path.isfile(p):
            return self.send_error(404)
        with open(p, "rb") as f:
            body = f.read()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_PUT(self):
        p = self._path()
        if not p:
            return
        n = int(self.headers.get("Content-Length", 0) or 0)
        if n < 0 or n > MAX:
            return self.send_error(413)
        data = self.rfile.read(n)
        with open(p + ".part", "wb") as f:
            f.write(data)
        os.replace(p + ".part", p)
        self.send_response(201)
        self.send_header("Content-Length", "0")
        self.end_headers()


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()
