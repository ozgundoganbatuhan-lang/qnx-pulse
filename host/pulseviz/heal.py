"""Self-healing supervisor: detect the inversion on the live stream, mitigate it
at run time, and measure the effect in the same run.

  pulseviz heal --source tcp:127.0.0.1:7311 --inject --once
  pulseviz web  --source tcp:127.0.0.1:7311 --heal

What it watches: the snapshots that qnx-pulse streams (cumulative histograms per
scenario). The difference between two snapshots gives the samples of that
interval, so every number below is a window of the current run, not a total.

Pattern: the probe is on the fixed-priority channel (`mode fixed`), the hog is
on, and server priority < hog priority < client priority. Evidence: the median
round trip of the current window is at least `ratio` times the inheriting
baseline of the same run (when the run has no baseline yet, the pattern alone
triggers and the result is judged afterwards).

Mitigation: `sweep 0; mode inherit` through the probe's own control channel
(the same path as `echo 'mode inherit' > /dev/pulse/ctl`). The client then
sends on the inheriting channel, so the kernel boosts the server to the client's
priority. This is a reroute inside the probe, which has both channels. In your
own system the lasting fix is a source change, so every heal event also carries
a recommendation with file and line when the sources are known.

Proof: the same window statistic (n, p50, p90, p99) before the mitigation and
after it, with wall-clock and target-uptime timestamps, written as one JSON
"heal event".
"""
from __future__ import annotations

import json
import re
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

from .model import Hist, SCENARIOS, bucket_lower, bucket_upper, fmt_ns, scen_index

FIXED_LOAD = scen_index(True, True)
INHERIT_LOAD = scen_index(False, True)
INHERIT_IDLE = scen_index(False, False)
MITIGATION = "sweep 0; mode inherit"
FLAG = "_NTO_CHF_FIXED_PRIORITY"
_SRC_EXT = {".c", ".h", ".cc", ".cpp", ".cxx", ".hpp"}
_COMMENT_LINE = re.compile(r"^\s*(\*|//|/\*)")


def delta(prev: dict[int, int] | None, cur: Hist) -> Hist:
    """Samples added to `cur` since the bucket counts `prev` were taken."""
    d = Hist()
    for i, c in cur.buckets.items():
        n = c - (prev.get(i, 0) if prev else 0)
        if n > 0:
            d.buckets[i] = n
            d.n += n
    if d.n:
        d.min_ns = bucket_lower(min(d.buckets))
        d.max_ns = min(bucket_upper(max(d.buckets)), cur.max_ns or bucket_upper(max(d.buckets)))
    return d


def merge(into: Hist, d: Hist) -> None:
    if not d.n:
        return
    for i, c in d.buckets.items():
        into.buckets[i] = into.buckets.get(i, 0) + c
    into.min_ns = d.min_ns if into.n == 0 else min(into.min_ns, d.min_ns)
    into.max_ns = max(into.max_ns, d.max_ns)
    into.n += d.n


def stats(h: Hist, seconds: float | None = None) -> dict:
    out = {"n": h.n, "p50_ns": h.pct(0.5), "p90_ns": h.pct(0.9), "p99_ns": h.pct(0.99)}
    if seconds is not None:
        out["window_s"] = round(seconds, 2)
    return out


def find_fixed_priority(dirs) -> list[dict]:
    """Source lines that create a channel with _NTO_CHF_FIXED_PRIORITY (comment lines skipped)."""
    hits: list[dict] = []
    for d in dirs or []:
        root = Path(d)
        files = [root] if root.is_file() else sorted(p for p in root.rglob("*") if p.suffix in _SRC_EXT)
        for p in files[:5000]:
            try:
                lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            for n, line in enumerate(lines, 1):
                if FLAG in line and not _COMMENT_LINE.match(line):
                    hits.append({"file": _display(p), "line": n, "text": line.strip()[:160]})
    return hits


def _display(p: Path) -> str:
    """Path relative to this checkout when the file is inside it (target/src/probe.c)."""
    try:
        return p.resolve().relative_to(Path(__file__).resolve().parents[2]).as_posix()
    except ValueError:
        return str(p)


def recommend(hits: list[dict], prio: dict) -> str:
    load = prio.get("load", "the interfering thread's priority")
    if hits:
        where = "; ".join(f"{h['file']} line {h['line']}" for h in hits[:4])
        more = f" (+{len(hits) - 4} more)" if len(hits) > 4 else ""
        return (f"ChannelCreate flags: remove {FLAG} at {where}{more}. If the server must keep a fixed "
                f"priority, run it above priority {load} instead.")
    return (f"Source not given (use --src DIR): find the ChannelCreate() or name_attach() call of the server "
            f"that this client sends to and remove {FLAG} from its flags, so the server inherits the client's "
            f"priority. If it must keep a fixed priority, run it above priority {load}.")


def default_src_dirs() -> list[str]:
    """The probe's own sources, when pulseviz runs from a checkout of the repository."""
    d = Path(__file__).resolve().parents[2] / "target" / "src"
    return [str(d)] if d.is_dir() else []


class Healer:
    """Feed it every snapshot with observe(); it calls `send` to mitigate."""

    def __init__(self, send=None, *, ratio: float = 3.0, min_samples: int = 200,
                 verify_samples: int = 200, verify_timeout_s: float = 30.0, max_heals: int = 3,
                 dry_run: bool = False, src_dirs=None, log: str | None = None, clock=time.time):
        self.send = send
        self.ratio, self.min_samples, self.verify_samples = ratio, min_samples, verify_samples
        self.verify_timeout_s, self.max_heals = verify_timeout_s, max_heals
        self.dry_run = dry_run or send is None
        self.src_dirs = default_src_dirs() if src_dirs is None else list(src_dirs)
        self.log, self.clock = log, clock
        self.events: list[dict] = []
        self.series: deque = deque(maxlen=600)      # [uptime_s, scenario index, window p50 ns, n]
        self.state = "watching"
        self.note = "watching for the inversion pattern"
        self._prev: list | None = None
        self._scen = -1
        self._since = 0.0
        self._prev_up = 0.0
        self._win = Hist()
        self._pending: dict | None = None
        self._hits: list | None = None

    # ---- helpers ---------------------------------------------------------
    def _now(self) -> str:
        return datetime.fromtimestamp(self.clock(), timezone.utc).isoformat(timespec="milliseconds")

    def _write(self, ev: dict) -> None:
        if self.log:
            with open(self.log, "a", encoding="utf-8") as f:
                f.write(json.dumps(ev) + "\n")

    def _recommendation(self, prio: dict) -> tuple[str, list]:
        if self._hits is None:
            self._hits = find_fixed_priority(self.src_dirs)
        return recommend(self._hits, prio), self._hits[:8]

    def status(self) -> dict:
        return {"armed": not self.dry_run, "state": self.state, "note": self.note,
                "ratio": self.ratio, "min_samples": self.min_samples,
                "events": self.events, "series": [list(p) for p in self.series]}

    # ---- the loop --------------------------------------------------------
    def observe(self, snap: dict) -> dict | None:
        """Returns a heal event when one was opened or completed by this snapshot."""
        hs, cfg = snap["H"], snap.get("cfg", {})
        up = float(snap.get("uptime_s", 0.0))
        idx = scen_index(cfg.get("mode") == "fixed", bool(cfg.get("load")))
        counts = [dict(h["ipc"].buckets) for h in hs]
        if self._prev is not None and any(hs[i]["ipc"].n < sum(self._prev[i].values()) for i in range(len(hs))):
            self._prev, self._scen = None, -1       # the probe was reset or restarted
        first = self._prev is None
        d = Hist() if first else delta(self._prev[idx], hs[idx]["ipc"])   # the first snapshot is history, not a window
        self._prev = counts
        if idx != self._scen:                       # the window starts at the previous snapshot
            self._scen, self._since, self._win = idx, (up if first else self._prev_up), Hist()
        self._prev_up = up
        merge(self._win, d)
        if d.n:
            self.series.append([round(up, 3), idx, d.pct(0.5), d.n])

        if self._pending is not None:
            return self._verify(snap, idx, up)
        if idx != FIXED_LOAD:
            if self.state != "healed":
                self.note = f"watching: {SCENARIOS[idx]}, no inversion pattern"
            return None
        prio = cfg.get("prio", {})
        c, l, s = prio.get("client"), prio.get("load"), prio.get("server")
        if None not in (c, l, s) and not (s < l < c):
            self.note = "fixed channel under load, but the priorities cannot invert (need server < load < client)"
            return None
        if self._win.n < self.min_samples:
            self.state = "watching"
            self.note = f"fixed-priority channel under load: collecting evidence ({self._win.n}/{self.min_samples} samples)"
            return None
        base, base_name = None, None
        for i in (INHERIT_LOAD, INHERIT_IDLE):
            if hs[i]["ipc"].n >= self.min_samples:
                base, base_name = hs[i]["ipc"], SCENARIOS[i]
                break
        before = stats(self._win, up - self._since)
        r = before["p50_ns"] / base.pct(0.5) if base and base.pct(0.5) else None
        if r is not None and r < self.ratio:
            self.note = (f"fixed-priority channel under load, but the median is only {r:.1f}x the {base_name} "
                         f"baseline (threshold {self.ratio:g}x): no action")
            return None
        healed = [e for e in self.events if e["status"] != "detected"]
        if len(healed) >= self.max_heals:
            self.note = f"inversion pattern present, but {self.max_heals} heals were already applied: not fighting the operator"
            return None
        if self.dry_run and self.events and self.events[-1]["status"] == "detected" \
                and self.events[-1]["_scen_since"] == self._since:
            return None                                # already reported for this stretch
        text, hits = self._recommendation(prio)
        ev = {
            "event": "heal", "id": len(self.events) + 1, "status": "detected",
            "detected_at": self._now(), "detected_uptime_s": round(up, 3),
            "target": snap.get("host"), "simulated": snap.get("src") == "sim",
            "pattern": {"scenario": SCENARIOS[idx], "priorities": prio,
                        "evidence": (f"window p50 {fmt_ns(before['p50_ns'])} is {r:.1f}x the {base_name} p50 "
                                     f"{fmt_ns(base.pct(0.5))}" if r is not None else
                                     "no inheriting baseline in this run yet: triggered by the pattern alone"),
                        "ratio_to_baseline": round(r, 2) if r is not None else None,
                        "baseline": base_name},
            "before": before, "after": None, "improvement_p50": None,
            "mitigation": MITIGATION, "applied": False, "ctl_result": None,
            "recommendation": text, "source_hits": hits,
            "_scen_since": self._since,
        }
        self.events.append(ev)
        if self.dry_run:
            self.note = "inversion pattern detected (watch only: start with --heal to mitigate)"
            self._write(_public(ev))
            return ev
        ok, msg = self.send(MITIGATION)
        ev["applied"], ev["ctl_result"] = bool(ok), msg
        ev["applied_at"] = self._now()
        if not ok:
            ev["status"] = "failed"
            self.state, self.note = "failed", f"could not apply the mitigation: {msg}"
            self._write(_public(ev))
            return ev
        ev["status"] = "verifying"
        self._pending = ev
        self.state, self.note = "verifying", "mitigation sent: measuring the effect"
        return ev

    def _verify(self, snap: dict, idx: int, up: float) -> dict | None:
        ev = self._pending
        if idx == INHERIT_LOAD:
            ev.setdefault("effective_uptime_s", round(self._since, 3))
            if self._win.n >= self.verify_samples:
                after = stats(self._win, up - self._since)
                ev["after"] = after
                gain = ev["before"]["p50_ns"] / after["p50_ns"] if after["p50_ns"] else 0.0
                ev["improvement_p50"] = round(gain, 2)
                ev["verified_at"], ev["verified_uptime_s"] = self._now(), round(up, 3)
                ok = gain >= self.ratio
                ev["status"] = "healed" if ok else "ineffective"
                self.state = ev["status"]
                self.note = (f"healed: median round trip {fmt_ns(ev['before']['p50_ns'])} -> "
                             f"{fmt_ns(after['p50_ns'])} ({gain:.1f}x)" if ok else
                             f"mitigation applied but the median improved only {gain:.1f}x")
                self._pending = None
                self._write(_public(ev))
                return ev
            self.note = f"mitigation applied: verifying ({self._win.n}/{self.verify_samples} samples)"
        if up - ev["detected_uptime_s"] > self.verify_timeout_s:
            ev["status"] = "failed"
            self.state = "failed"
            self.note = f"the target did not reach inherit/load within {self.verify_timeout_s:g} s of the mitigation"
            self._pending = None
            self._write(_public(ev))
            return ev
        return None


def _public(ev: dict) -> dict:
    return {k: v for k, v in ev.items() if not k.startswith("_")}


def public_status(h: Healer) -> dict:
    s = h.status()
    s["events"] = [_public(e) for e in s["events"]]
    return s


def format_event(ev: dict) -> str:
    b, a = ev["before"], ev.get("after")
    out = [f"heal event #{ev['id']} [{ev['status']}]{' (SIMULATED)' if ev.get('simulated') else ''}  "
           f"target {ev.get('target')}  detected {ev['detected_at']} (uptime {ev['detected_uptime_s']} s)",
           f"  pattern   : {ev['pattern']['scenario']}, priorities {ev['pattern']['priorities']}; {ev['pattern']['evidence']}",
           f"  before    : n={b['n']}  p50 {fmt_ns(b['p50_ns'])}  p99 {fmt_ns(b['p99_ns'])}  ({b.get('window_s')} s window)"]
    if ev["applied"]:
        out.append(f"  mitigation: '{ev['mitigation']}' -> {ev['ctl_result']}  at {ev.get('applied_at')}")
    else:
        out.append(f"  mitigation: '{ev['mitigation']}' NOT applied ({ev['ctl_result'] or 'watch only'})")
    if a:
        out.append(f"  after     : n={a['n']}  p50 {fmt_ns(a['p50_ns'])}  p99 {fmt_ns(a['p99_ns'])}  "
                   f"({a.get('window_s')} s window)  ->  p50 improved {ev['improvement_p50']}x")
    out.append(f"  code fix  : {ev['recommendation']}")
    return "\n".join(out)


def run(src, healer: Healer, *, inject: bool = False, once: bool = False, timeout: float = 120.0,
        out=print) -> int:
    """Blocking supervisor loop for the CLI. Exit code 0 when a heal was verified (or, in a dry run, detected)."""
    end = time.monotonic() + timeout
    seen, stage, last_note = None, "baseline" if inject else "", ""
    if inject:
        ok, msg = src.send("sweep 0; mode inherit; load on")
        out(f"inject: baseline first, 'sweep 0; mode inherit; load on' -> {msg}")
        if not ok:
            return 2
    result = 1
    while time.monotonic() < end:
        snap = src.latest()
        if snap is None or snap is seen:
            if getattr(src, "readonly", False) and seen is not None and "end of recording" in src.status:
                break
            time.sleep(0.05)
            continue
        seen = snap
        ev = healer.observe(snap)
        if stage == "baseline" and snap["cfg"].get("mode") == "inherit" and snap["cfg"].get("load") \
                and healer._win.n >= healer.min_samples:
            ok, msg = src.send("mode fixed")
            out(f"inject: fault, 'mode fixed' -> {msg}  (baseline inherit/load p50 {fmt_ns(healer._win.pct(0.5))}, n={healer._win.n})")
            stage = ""
        if healer.note != last_note:
            last_note = healer.note
            out(f"[uptime {snap.get('uptime_s', 0):.1f} s] {healer.note}")
        if ev is not None and ev["status"] != "verifying":
            out(format_event(ev))
            if ev["status"] in ("healed", "detected"):
                result = 0
            if once or ev["status"] == "failed":
                return 0 if ev["status"] in ("healed", "detected") else 1
    return result
