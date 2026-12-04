"""Histogram model shared by the simulator, the parsers and the UIs.

Bucket math mirrors target/src/stats.c exactly (log-linear, 8 sub-buckets per
octave, 32 ns .. ~537 ms). host/tests/test_pulseviz.py CrossCheck verifies that a JSON
snapshot rendered by the C code round-trips through this module.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

SUB_BITS = 3
SUB = 1 << SUB_BITS
MIN_SHIFT = 5
OCTAVES = 24
NBUCKETS = OCTAVES * SUB + 2

SCENARIOS = ("inherit/idle", "inherit/load", "fixed/idle", "fixed/load")
METRICS = ("ipc", "pulse", "wake")
METRIC_LABELS = {
    "ipc": "MsgSend round trip",
    "pulse": "MsgSendPulse one-way",
    "wake": "timer wake-up lateness",
}


def scen_index(fixed: bool, load: bool) -> int:
    return (2 if fixed else 0) + (1 if load else 0)


def bucket_index(ns: int) -> int:
    if ns < (1 << MIN_SHIFT):
        return 0
    o = ns.bit_length() - 1 - MIN_SHIFT
    if o >= OCTAVES:
        return NBUCKETS - 1
    sub = (ns >> (o + MIN_SHIFT - SUB_BITS)) & (SUB - 1)
    return 1 + o * SUB + sub


def bucket_lower(idx: int) -> int:
    if idx <= 0:
        return 0
    if idx >= NBUCKETS - 1:
        return 1 << (MIN_SHIFT + OCTAVES)
    o, sub = divmod(idx - 1, SUB)
    return (SUB + sub) << (o + MIN_SHIFT - SUB_BITS)


def bucket_upper(idx: int) -> int:
    if idx <= 0:
        return 1 << MIN_SHIFT
    if idx >= NBUCKETS - 1:
        return 2**64 - 1
    o, sub = divmod(idx - 1, SUB)
    return (SUB + sub + 1) << (o + MIN_SHIFT - SUB_BITS)


@dataclass
class Hist:
    n: int = 0
    min_ns: int = 0
    max_ns: int = 0
    mean_ns: float = 0.0
    m2: float = 0.0
    buckets: dict[int, int] = field(default_factory=dict)
    _sd: float | None = None          # set when parsed from JSON

    def add(self, ns: int) -> None:
        ns = max(0, int(ns))
        i = bucket_index(ns)
        self.buckets[i] = self.buckets.get(i, 0) + 1
        if self.n == 0 or ns < self.min_ns:
            self.min_ns = ns
        if ns > self.max_ns:
            self.max_ns = ns
        self.n += 1
        d = ns - self.mean_ns
        self.mean_ns += d / self.n
        self.m2 += d * (ns - self.mean_ns)

    @property
    def sd(self) -> float:
        if self._sd is not None:
            return self._sd
        return math.sqrt(self.m2 / (self.n - 1)) if self.n > 1 else 0.0

    def pct(self, p: float) -> int:
        """Conservative percentile, identical to ps_hist_pct()."""
        if self.n == 0:
            return 0
        if p <= 0:
            return self.min_ns
        if p >= 1:
            return self.max_ns
        target = max(1, math.ceil(p * self.n))
        acc = 0
        for i in sorted(self.buckets):
            acc += self.buckets[i]
            if acc >= target:
                return min(max(bucket_upper(i), self.min_ns), self.max_ns)
        return self.max_ns

    def to_json(self) -> dict:
        return {
            "n": self.n,
            "min": self.min_ns if self.n else 0,
            "max": self.max_ns,
            "mean": round(self.mean_ns, 1),
            "sd": round(self.sd, 1),
            "p50": self.pct(0.50),
            "p90": self.pct(0.90),
            "p99": self.pct(0.99),
            "p999": self.pct(0.999),
            "b": [[i, c] for i, c in sorted(self.buckets.items()) if c],
        }

    @classmethod
    def from_json(cls, d: dict) -> "Hist":
        h = cls(
            n=int(d.get("n", 0)),
            min_ns=int(d.get("min", 0)),
            max_ns=int(d.get("max", 0)),
            mean_ns=float(d.get("mean", 0.0)),
            buckets={int(i): int(c) for i, c in d.get("b", [])},
        )
        h._sd = float(d.get("sd", 0.0))
        return h


def new_scenarios() -> list[dict[str, Hist]]:
    return [{m: Hist() for m in METRICS} for _ in SCENARIOS]


def parse_snapshot(obj: dict) -> dict:
    """Validate a snapshot dict and attach parsed Hist objects under 'H'."""
    if obj.get("v") != 1 or "scen" not in obj:
        raise ValueError("not a qnx-pulse v1 snapshot")
    hs = []
    for s in obj["scen"]:
        hs.append({m: Hist.from_json(s.get(m, {})) for m in METRICS})
    if len(hs) != len(SCENARIOS):
        raise ValueError("snapshot must contain 4 scenarios")
    obj["H"] = hs
    return obj


def strip_parsed(obj: dict) -> dict:
    return {k: v for k, v in obj.items() if k != "H"}


def fmt_ns(ns: float) -> str:
    ns = float(ns)
    if ns < 10_000:
        return f"{ns:.0f} ns"
    if ns < 1_000_000:
        return f"{ns / 1e3:.1f} us"
    return f"{ns / 1e6:.2f} ms"


_DUR = re.compile(r"^\s*([0-9]*\.?[0-9]+)\s*(ns|us|µs|ms|s)?\s*$")


def parse_duration(text: str) -> int:
    """'50us' -> 50000 (ns). Bare numbers are nanoseconds."""
    m = _DUR.match(text)
    if not m:
        raise ValueError(f"bad duration: {text!r}")
    val = float(m.group(1))
    mult = {"ns": 1, None: 1, "us": 1e3, "µs": 1e3, "ms": 1e6, "s": 1e9}[m.group(2)]
    return int(val * mult)


def verdict(hs: list[dict[str, Hist]]) -> str:
    """Same rule as ps_verdict() in render.c."""
    inh = hs[scen_index(False, True)]["ipc"]
    fix = hs[scen_index(True, True)]["ipc"]
    if inh.n < 100 or fix.n < 100:
        return "collecting: run 'sweep 5' to compare inherit vs fixed under load"
    pi, pf = inh.pct(0.99), fix.pct(0.99)
    ratio = pf / pi if pi else 0.0
    if ratio >= 5.0:
        return (f"PRIORITY INVERSION without inheritance: p99 RTT {fmt_ns(pf)} vs "
                f"{fmt_ns(pi)} ({ratio:.0f}x). QNX priority inheritance bounds the "
                "server's latency.")
    return (f"no inversion observed under load: p99 RTT fixed {fmt_ns(pf)} vs inherit "
            f"{fmt_ns(pi)} ({ratio:.1f}x)")
