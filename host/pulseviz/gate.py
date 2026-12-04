"""CI latency gate: fail a build when a QNX latency budget is exceeded.

  pulseviz gate --source file:run.json --scenario inherit/load --metric ipc \
                --p99 50us --p999 200us --min-samples 5000

Ratio mode compares two scenarios of the same run. A ratio survives emulation
(QEMU) where an absolute budget does not:

  pulseviz gate --source file:run.jsonl --max-ratio inherit/load:inherit/idle --p50 2
"""
from __future__ import annotations

from .model import SCENARIOS, fmt_ns, parse_duration


def check(snap: dict, scenario: str, metric: str, limits: dict[str, str],
          min_samples: int = 1000) -> tuple[bool, list[str]]:
    if scenario not in SCENARIOS:
        return False, [f"unknown scenario {scenario!r}; choose one of {', '.join(SCENARIOS)}"]
    h = snap["H"][SCENARIOS.index(scenario)][metric]
    lines, ok = [], True
    if h.n < min_samples:
        return False, [f"FAIL {scenario} {metric}: only {h.n} samples (< {min_samples})"]
    for key, p in (("p50", .5), ("p99", .99), ("p999", .999), ("max", 1.0)):
        if key not in limits or limits[key] is None:
            continue
        budget = parse_duration(limits[key])
        got = h.pct(p)
        passed = got <= budget
        ok &= passed
        lines.append(f"{'PASS' if passed else 'FAIL'} {scenario} {metric} {key}: "
                     f"{fmt_ns(got)} (budget {fmt_ns(budget)})")
    if not lines:
        lines.append(f"PASS {scenario} {metric}: {h.n} samples, no limits given")
    if snap.get("src") == "sim":
        lines.append("note: snapshot is SIMULATED")
    return ok, lines


def check_ratio(snap: dict, pair: str, metric: str, limits: dict[str, str],
                min_samples: int = 1000) -> tuple[bool, list[str]]:
    """Fail when percentile(A) / percentile(B) exceeds a limit. pair = 'A:B'."""
    num, _, den = pair.partition(":")
    for name in (num, den):
        if name not in SCENARIOS:
            return False, [f"bad --max-ratio {pair!r}: use A:B with A and B from {', '.join(SCENARIOS)}"]
    a = snap["H"][SCENARIOS.index(num)][metric]
    b = snap["H"][SCENARIOS.index(den)][metric]
    for name, h in ((num, a), (den, b)):
        if h.n < min_samples:
            return False, [f"FAIL {name} {metric}: only {h.n} samples (< {min_samples})"]
    lines, ok = [], True
    for key, p in (("p50", .5), ("p99", .99), ("p999", .999), ("max", 1.0)):
        if limits.get(key) is None:
            continue
        try:
            limit = float(str(limits[key]).rstrip("xX"))
        except ValueError:
            return False, [f"bad ratio limit for {key}: {limits[key]!r} (use a number such as 2 or 2.5x)"]
        x, y = a.pct(p), b.pct(p)
        ratio = x / y if y else float("inf")
        passed = ratio <= limit
        ok &= passed
        lines.append(f"{'PASS' if passed else 'FAIL'} {num} / {den} {metric} {key}: "
                     f"{ratio:.2f}x ({fmt_ns(x)} / {fmt_ns(y)}, limit {limit:g}x)")
    if not lines:
        return False, ["FAIL: --max-ratio needs at least one limit, e.g. --p50 2"]
    if snap.get("src") == "sim":
        lines.append("note: snapshot is SIMULATED")
    return ok, lines
