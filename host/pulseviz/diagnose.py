"""Rule-based diagnosis of a qnx-pulse snapshot.

Each finding names the QNX mechanism behind the numbers, so a robotics or
automotive engineer can act on it (keep the default inheriting channel, raise
the server priority, change the clock period, pin threads, ...).
"""
from __future__ import annotations

from dataclasses import dataclass

from .model import SCENARIOS, fmt_ns, scen_index


@dataclass
class Finding:
    severity: str        # "critical" | "warn" | "info" | "ok"
    title: str
    detail: str

    def as_dict(self) -> dict:
        return {"severity": self.severity, "title": self.title, "detail": self.detail}


def diagnose(snap: dict) -> list[Finding]:
    hs = snap["H"]
    cfg = snap.get("cfg", {})
    out: list[Finding] = []
    total = sum(h["ipc"].n for h in hs)
    if total == 0:
        return [Finding("info", "No samples yet",
                        "Start the probe or wait a second. Try 'sweep 5' to visit all scenarios.")]

    inh_load = hs[scen_index(False, True)]["ipc"]
    fix_load = hs[scen_index(True, True)]["ipc"]
    inh_idle = hs[scen_index(False, False)]["ipc"]

    # 1. Priority inversion (the headline experiment)
    if inh_load.n >= 100 and fix_load.n >= 100:
        pi, pf = inh_load.pct(0.99), fix_load.pct(0.99)
        ratio = pf / pi if pi else 0
        duty = cfg.get("duty", 90)
        spin_ns = duty * 100_000            # duty% of the 10 ms load period
        beyond = (" The tail exceeds the load's spin window, so host/VM scheduling adds to it "
                  "(expected under QEMU TCG)." if pf > 2 * spin_ns else "")
        if ratio >= 5:
            out.append(Finding(
                "critical", f"Priority inversion: {ratio:.0f}x worse p99 without inheritance",
                f"With _NTO_CHF_FIXED_PRIORITY the prio-{cfg.get('prio', {}).get('server', 10)} "
                f"server waits behind the prio-{cfg.get('prio', {}).get('load', 20)} load "
                f"(p99 {fmt_ns(pf)}; load spin window {duty * 0.1:.1f} ms).{beyond} "
                f"With QNX's default priority inheritance the server runs at the client's "
                f"priority while serving it: p99 {fmt_ns(pi)}. Median round trip: "
                f"{fmt_ns(fix_load.pct(0.5))} vs {fmt_ns(inh_load.pct(0.5))} "
                f"({fix_load.pct(0.5) / max(inh_load.pct(0.5), 1):.0f}x). Keep inheritance on for "
                "control-loop servers, or run the server above every interfering thread."))
        else:
            out.append(Finding(
                "ok", "No inversion under load",
                f"fixed/load p99 {fmt_ns(pf)} vs inherit/load p99 {fmt_ns(pi)} ({ratio:.1f}x). "
                "If you expected one, check that the probe threads share one CPU (-c 0)."))
    else:
        missing = [SCENARIOS[i] for i in (1, 3) if hs[i]["ipc"].n < 100]
        out.append(Finding("info", "Comparison incomplete",
                           f"Need >=100 samples in {', '.join(missing)}. Send 'sweep 5'."))

    # 2. Inheritance actually protects the client under load
    if inh_idle.n >= 100 and inh_load.n >= 100:
        a, b = inh_idle.pct(0.99), inh_load.pct(0.99)
        if b > 3 * a and b - a > 20_000:
            out.append(Finding(
                "warn", "Load still leaks into the inheriting path",
                f"inherit p99 rises from {fmt_ns(a)} (idle) to {fmt_ns(b)} (load). Look for "
                "interrupts or a higher-priority thread on the probe CPU (pidin -p qnx-pulse shows thread priorities)."))

    # 3. Timer granularity
    for i, name in enumerate(SCENARIOS):
        w = hs[i]["wake"]
        if w.n >= 100 and w.pct(0.5) > 200_000:
            out.append(Finding(
                "warn", f"Timer wake-ups are coarse in {name}",
                f"median lateness {fmt_ns(w.pct(0.5))}: periodic deadlines snap to the system "
                "tick. Check ClockPeriod() (qnx-pulse -k 100000 sets 100 us), or drive the loop "
                "from a hardware interrupt / pulse instead of a timer."))
            break

    # 4. Outliers in the idle baseline = platform noise.
    # p99.9 needs >= 10,000 samples to mean anything; below that, judge by p99.
    if inh_idle.n >= 1000:
        p50 = inh_idle.pct(0.5)
        name, tail, limit = (("p99.9", inh_idle.pct(0.999), 20) if inh_idle.n >= 10_000
                             else ("p99", inh_idle.pct(0.99), 5))
        if p50 and tail / p50 > limit:
            out.append(Finding(
                "warn", "Heavy tail on an idle system",
                f"inherit/idle {name} {fmt_ns(tail)} is {tail / p50:.0f}x the median. On QEMU this is "
                "usually the host (vCPU preemption, VM exits); on hardware check SMIs and power "
                "management. Do not budget a control loop from VM numbers."))

    # 5. Overruns
    ov = snap.get("overruns", 0)
    if ov:
        out.append(Finding(
            "warn", f"{ov} missed periods",
            f"The client could not keep {cfg.get('rate', '?')} Hz: a round trip took longer than "
            "a period. Expected in fixed/load; anywhere else, lower the rate or raise priorities."))

    if snap.get("src") == "sim":
        out.append(Finding("info", "Simulated data",
                           "These numbers come from the built-in model, not from a QNX target."))
    return out
