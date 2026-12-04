"""Simulated qnx-pulse target.

Lets the visualizer, the CI gate and the codelab run without QNX. It models the
same experiment as target/src/probe.c:

* client (prio 40) sends a message every 1/rate s, server (prio 10) echoes it;
* an optional hog (prio 20) spins `duty` % of every 10 ms period on the same CPU;
* with an inheriting channel the server runs at prio 40 while serving, so the
  hog only adds cache noise;
* with a fixed-priority channel a message that arrives while the hog spins
  waits for the rest of the spin window -> fat tail ~ U(0, duty*10ms).

Numbers are illustrative, not measurements. Snapshots are tagged "src":"sim"
and every UI shows a SIMULATED badge for them.
"""
from __future__ import annotations

import random
import socket
import threading
import time

from .model import SCENARIOS, METRICS, new_scenarios, scen_index, verdict

LOAD_PERIOD_NS = 10_000_000


class Simulator:
    def __init__(self, seed: int | None = None, speed: float = 1.0):
        self.rng = random.Random(seed)
        self.speed = speed
        self.lock = threading.Lock()
        self.cfg = {"mode": "inherit", "load": 0, "duty": 90, "rate": 1000,
                    "size": 64, "sweep": 0, "paused": 0}
        self.hs = new_scenarios()
        self.t0 = time.monotonic()
        self.overruns = 0
        self.last_cmd = ""
        self.last_result = ""
        self._sweep_t = 0.0
        self._sim_time = 0.0

    # -- control language (same grammar as target/src/ctl.c) --------------
    def control(self, text: str) -> tuple[bool, str]:
        with self.lock:
            new = dict(self.cfg)
            reset = False
            msg = "ok"
            for raw in text.replace(";", "\n").split("\n"):
                parts = raw.split()
                if not parts:
                    continue
                cmd, arg = parts[0].lower(), (parts[1] if len(parts) > 1 else None)
                ok = True
                if cmd == "mode" and arg in ("inherit", "fixed"):
                    new["mode"] = arg
                elif cmd == "load" and arg in ("on", "off"):
                    new["load"] = 1 if arg == "on" else 0
                elif cmd in ("duty", "rate", "size", "sweep"):
                    lo, hi = {"duty": (1, 99), "rate": (1, 20000),
                              "size": (1, 65536), "sweep": (0, 3600)}[cmd]
                    ok = arg is not None and arg.isdigit() and lo <= int(arg) <= hi
                    if ok:
                        new[cmd] = int(arg)
                elif cmd == "pause":
                    new["paused"] = 1
                elif cmd == "resume":
                    new["paused"] = 0
                elif cmd == "reset":
                    reset = True
                elif cmd == "help":
                    msg = ("mode inherit|fixed; load on|off; duty N; rate N; size N; "
                           "sweep N; pause; resume; reset; quit")
                elif cmd == "quit":
                    pass
                else:
                    self.last_cmd, self.last_result = text.strip(), f"unknown command '{cmd}'"
                    return False, self.last_result
                if not ok:
                    self.last_cmd, self.last_result = text.strip(), f"bad argument for '{cmd}'"
                    return False, self.last_result
            self.cfg = new
            if reset:
                self.hs = new_scenarios()
                self.overruns = 0
            self.last_cmd, self.last_result = text.strip(), msg
            return True, msg

    # -- physics ------------------------------------------------------------
    def _lognorm(self, median_ns: float, sigma: float) -> float:
        return median_ns * self.rng.lognormvariate(0.0, sigma)

    def _one(self, fixed: bool, load: bool, size: int, duty: int, period_ns: float):
        r = self.rng
        base_ipc = 2600 + size * 0.35            # copy cost grows with payload
        ipc = self._lognorm(base_ipc, 0.22)
        pulse = self._lognorm(1300, 0.25)
        wake = self._lognorm(5200, 0.35)
        if r.random() < 0.004:                   # hypervisor exits / SMIs
            ipc *= r.uniform(3, 12)
            wake *= r.uniform(3, 12)
        if load:
            ipc *= 1.08                          # cache pollution from the hog
            wake *= 1.05
            if fixed:
                spin = LOAD_PERIOD_NS * duty / 100.0
                phase = r.uniform(0, LOAD_PERIOD_NS)
                if phase < spin:                 # server must wait for the hog
                    ipc += spin - phase
                    pulse += max(0.0, spin - phase - r.uniform(0, ipc))
        overrun = ipc > period_ns
        return int(ipc), int(pulse), int(wake), overrun

    def step(self, dt: float) -> None:
        with self.lock:
            cfg = dict(self.cfg)
        dt *= self.speed
        self._sim_time += dt
        if cfg["sweep"]:
            self._sweep_t += dt
            if self._sweep_t >= cfg["sweep"]:
                self._sweep_t = 0.0
                with self.lock:
                    idx = (scen_index(self.cfg["mode"] == "fixed", self.cfg["load"]) + 1) % 4
                    self.cfg["mode"] = "fixed" if idx & 2 else "inherit"
                    self.cfg["load"] = idx & 1
                return
        if cfg["paused"]:
            return
        fixed, load = cfg["mode"] == "fixed", bool(cfg["load"])
        period_ns = 1e9 / cfg["rate"]
        # The client is blocked during a slow round trip, so it completes fewer
        # periods: walk simulated time instead of drawing a fixed sample count.
        budget, samples = dt * 1e9, []
        while budget > 0:
            s = self._one(fixed, load, cfg["size"], cfg["duty"], period_ns)
            samples.append(s)
            budget -= max(period_ns, s[0])
        with self.lock:
            h = self.hs[scen_index(fixed, load)]
            for ipc, pulse, wake, over in samples:
                h["ipc"].add(ipc)
                h["pulse"].add(pulse)
                h["wake"].add(wake)
                self.overruns += over

    def snapshot(self) -> dict:
        with self.lock:
            cfg = dict(self.cfg)
            scen = []
            for i, name in enumerate(SCENARIOS):
                scen.append({"id": name, "mode": "fixed" if i & 2 else "inherit",
                             "load": i & 1,
                             **{m: self.hs[i][m].to_json() for m in METRICS}})
            v = verdict(self.hs)
            return {
                "v": 1, "tool": "qnx-pulse", "version": "0.3.0", "src": "sim",
                "host": "simulator", "uptime_s": round(self._sim_time, 3),
                "cps": 2_500_000_000, "overruns": self.overruns,
                "cfg": {**cfg, "cpu": 0, "prio": {"client": 40, "load": 20, "server": 10}},
                "last_cmd": self.last_cmd, "last_result": self.last_result,
                "verdict": v, "scen": scen,
            }


def run_sim_server(port: int, seed: int | None = None, interval: float = 0.5) -> None:
    """Serve the simulator over the real TCP protocol (for testing TcpSource)."""
    import json

    sim = Simulator(seed=seed)
    stop = threading.Event()

    def ticker():
        while not stop.is_set():
            sim.step(0.1)
            time.sleep(0.1)

    threading.Thread(target=ticker, daemon=True).start()
    srv = socket.create_server(("127.0.0.1", port))
    print(f"simulated qnx-pulse on tcp://127.0.0.1:{port}")

    def handle(conn: socket.socket):
        conn.settimeout(interval)
        buf = b""
        try:
            while True:
                conn.sendall((json.dumps(sim.snapshot()) + "\n").encode())
                try:
                    data = conn.recv(256)
                    if not data:
                        return
                    buf += data
                    while b"\n" in buf:
                        line, buf = buf.split(b"\n", 1)
                        ok, msg = sim.control(line.decode(errors="replace"))
                        ack = {"ack": line.decode(errors="replace"), "ok": ok, "msg": msg}
                        conn.sendall((json.dumps(ack) + "\n").encode())
                except socket.timeout:
                    pass
        except OSError:
            return
        finally:
            conn.close()

    try:
        while True:
            c, _ = srv.accept()
            threading.Thread(target=handle, args=(c,), daemon=True).start()
    except KeyboardInterrupt:
        stop.set()
