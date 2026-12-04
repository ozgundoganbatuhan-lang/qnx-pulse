"""Data sources for pulseviz.

  sim                 built-in simulator (no QNX needed)
  tcp:HOST:PORT       qnx-pulse TCP stream (default port 7311)
  ssh:USER@HOST[:P]   polls /dev/pulse/hist.json over ssh, controls via /dev/pulse/ctl
  file:PATH           replays a JSON snapshot or a JSONL recording

Every source exposes .latest() -> parsed snapshot | None, .send(cmd) -> (ok, msg),
.status (human readable) and .close().
"""
from __future__ import annotations

import json
import re
import shlex
import socket
import subprocess
import threading
import time
from pathlib import Path

from .model import parse_snapshot, strip_parsed
from .sim import Simulator

SAFE_CMD = re.compile(r"^[a-zA-Z0-9 ;]{1,120}$")


class Source:
    readonly = False          # True for recordings: the UI disables its controls

    def __init__(self, record: str | None = None):
        self._latest: dict | None = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self.status = "starting"
        self._rec = open(record, "a", encoding="utf-8") if record else None

    def _publish(self, obj: dict) -> None:
        snap = parse_snapshot(obj)
        with self._lock:
            self._latest = snap
        if self._rec:
            self._rec.write(json.dumps(strip_parsed(snap)) + "\n")
            self._rec.flush()

    def latest(self) -> dict | None:
        with self._lock:
            return self._latest

    def send(self, cmd: str) -> tuple[bool, str]:
        return False, "this source is read-only"

    def close(self) -> None:
        self._stop.set()
        if self._rec:
            self._rec.close()


class SimSource(Source):
    def __init__(self, seed: int | None = None, speed: float = 1.0, **kw):
        super().__init__(**kw)
        self.sim = Simulator(seed=seed, speed=speed)
        self.status = "SIMULATED data (no QNX target)"
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        last = time.monotonic()
        next_pub = 0.0
        while not self._stop.is_set():
            time.sleep(0.05)
            now = time.monotonic()
            self.sim.step(now - last)
            last = now
            if now >= next_pub:
                self._publish(self.sim.snapshot())
                next_pub = now + 0.5

    def send(self, cmd: str):
        ok, msg = self.sim.control(cmd)
        self._publish(self.sim.snapshot())
        return ok, msg


class TcpSource(Source):
    def __init__(self, host: str, port: int = 7311, **kw):
        super().__init__(**kw)
        self.addr = (host, port)
        self.sock: socket.socket | None = None
        self._acks: list[dict] = []
        self._ack_cv = threading.Condition()
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        backoff = 0.5
        while not self._stop.is_set():
            try:
                self.status = f"connecting to tcp://{self.addr[0]}:{self.addr[1]}"
                s = socket.create_connection(self.addr, timeout=5)
                s.settimeout(None)
                self.sock = s
                self.status = f"live: qnx-pulse @ {self.addr[0]}:{self.addr[1]}"
                backoff = 0.5
                f = s.makefile("r", encoding="utf-8", errors="replace")
                for line in f:
                    if self._stop.is_set():
                        break
                    line = line.strip()
                    if not line.startswith("{"):
                        continue
                    obj = json.loads(line)
                    if "ack" in obj:
                        with self._ack_cv:
                            self._acks.append(obj)
                            self._ack_cv.notify_all()
                    else:
                        self._publish(obj)
                self.status = "disconnected; retrying"
            except (OSError, ValueError) as e:
                self.status = f"tcp error: {e}; retrying"
            self.sock = None
            time.sleep(backoff)
            backoff = min(backoff * 2, 5.0)

    def send(self, cmd: str):
        if not SAFE_CMD.match(cmd):
            return False, "rejected: commands may only contain letters, digits, spaces and ';'"
        s = self.sock
        if not s:
            return False, "not connected"
        with self._ack_cv:
            self._acks.clear()
        try:
            s.sendall((cmd + "\n").encode())
        except OSError as e:
            return False, str(e)
        with self._ack_cv:
            self._ack_cv.wait_for(lambda: self._acks, timeout=2.0)
            if not self._acks:
                return True, "sent (no ack)"
            a = self._acks[-1]
            return bool(a.get("ok")), a.get("msg", "")

    def close(self):
        super().close()
        if self.sock:
            try:
                self.sock.close()
            except OSError:
                pass


class SshSource(Source):
    """Uses the resource manager directly: cat /dev/pulse/hist.json, echo > /dev/pulse/ctl."""

    def __init__(self, target: str, interval: float = 0.5, **kw):
        super().__init__(**kw)
        host, _, port = target.partition(":") if target.count(":") == 1 else (target, "", "")
        self.ssh = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5"]
        if port:
            self.ssh += ["-p", port]
        self.ssh.append(host)
        self.interval = interval
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        remote = f"while :; do cat /dev/pulse/hist.json; sleep {self.interval}; done"
        while not self._stop.is_set():
            self.status = "ssh: connecting"
            try:
                p = subprocess.Popen(self.ssh + [remote], stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, text=True)
            except OSError as e:
                self.status = f"ssh error: {e}"
                time.sleep(2)
                continue
            self.status = f"live via ssh: {self.ssh[-1]}:/dev/pulse/hist.json"
            for line in p.stdout:  # type: ignore[union-attr]
                if self._stop.is_set():
                    p.kill()
                    return
                line = line.strip()
                if line.startswith("{"):
                    try:
                        self._publish(json.loads(line))
                    except ValueError:
                        pass
            err = (p.stderr.read() if p.stderr else "").strip()
            self.status = f"ssh exited: {err[:120] or 'no output'}; retrying"
            time.sleep(2)

    def send(self, cmd: str):
        if not SAFE_CMD.match(cmd):
            return False, "rejected: commands may only contain letters, digits, spaces and ';'"
        remote = f"echo {shlex.quote(cmd)} > /dev/pulse/ctl"
        r = subprocess.run(self.ssh + [remote], capture_output=True, text=True, timeout=10)
        return r.returncode == 0, (r.stderr.strip() or "ok")


class FileSource(Source):
    readonly = True

    def __init__(self, path: str, interval: float = 0.5, **kw):
        super().__init__(**kw)
        text = Path(path).read_text(encoding="utf-8").strip()
        if text.startswith("{") and "\n" not in text:
            self.frames = [json.loads(text)]
        else:
            self.frames = [json.loads(l) for l in text.splitlines() if l.strip().startswith("{")]
            self.frames = [f for f in self.frames if "scen" in f]
        if not self.frames:
            raise ValueError(f"{path}: no qnx-pulse snapshots found")
        self.status = f"replaying {path} ({len(self.frames)} frame(s))"
        self.interval = interval
        self._publish(self.frames[0])
        if len(self.frames) > 1:
            threading.Thread(target=self._run, daemon=True).start()

    def final(self) -> dict:
        """The last frame of the recording (what dump/diagnose/gate/explain use)."""
        return parse_snapshot(dict(self.frames[-1]))

    def _run(self):
        for f in self.frames[1:]:
            if self._stop.wait(self.interval):
                return
            self._publish(f)
        self.status += " - end of recording"


def open_source(spec: str, record: str | None = None, seed: int | None = None) -> Source:
    if spec == "sim" or spec.startswith("sim:"):
        speed = float(spec.split(":", 1)[1]) if ":" in spec else 1.0
        return SimSource(seed=seed, speed=speed, record=record)
    if spec.startswith("tcp:"):
        rest = spec[4:]
        host, _, port = rest.rpartition(":")
        if not host:
            host, port = rest, "7311"
        return TcpSource(host, int(port), record=record)
    if spec.startswith("ssh:"):
        return SshSource(spec[4:], record=record)
    if spec.startswith("file:"):
        return FileSource(spec[5:], record=record)
    if Path(spec).exists():
        return FileSource(spec, record=record)
    raise ValueError(f"unknown source {spec!r} (use sim, tcp:HOST:PORT, ssh:USER@HOST, file:PATH)")


def wait_first(src: Source, timeout: float = 10.0) -> dict | None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        snap = src.latest()
        if snap is not None:
            return snap
        time.sleep(0.05)
    return None
