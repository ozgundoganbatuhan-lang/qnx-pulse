"""Optional AI explanation of a run (pulseviz explain).

Sends ONLY the aggregate latency numbers and the rule-based findings (no
source code, no host names) to Claude and asks for a short engineering
explanation plus concrete QNX next steps. Requires `pip install anthropic`
and an Anthropic credential (ANTHROPIC_API_KEY or `ant auth login`).
Without them it falls back to the rule-based findings.
"""
from __future__ import annotations

import json

from .diagnose import diagnose
from .model import METRICS, SCENARIOS

MODEL = "claude-opus-5-5"

SYSTEM = (
    "You are a QNX Neutrino real-time performance engineer. You receive latency "
    "percentiles from qnx-pulse, a probe that measures MsgSend round trips, "
    "MsgSendPulse delivery and timer wake-up lateness on QNX 8.0 in four scenarios: "
    "inheriting channel vs _NTO_CHF_FIXED_PRIORITY channel, each with and without a "
    "medium-priority CPU hog pinned to the same CPU (client prio 40, hog 20, server 10 "
    "by default). Explain what the numbers show in at most 180 words, name the QNX "
    "mechanism responsible, say whether the result is trustworthy (simulated or QEMU "
    "data is not a hardware budget), and finish with 3 concrete next steps an engineer "
    "can run with qnx-pulse or standard QNX tools (pidin, tracelogger, ClockPeriod, "
    "runmask). Plain text, no markdown headings."
)


def summarize(snap: dict) -> dict:
    hs = snap["H"]
    rows = {}
    for i, name in enumerate(SCENARIOS):
        rows[name] = {
            m: {k: hs[i][m].pct(p) for k, p in (("p50", .5), ("p99", .99), ("p999", .999))}
            | {"n": hs[i][m].n, "max": hs[i][m].max_ns}
            for m in METRICS if hs[i][m].n
        }
    return {
        "source": snap.get("src", "qnx"),
        "config": {k: v for k, v in snap.get("cfg", {}).items() if k != "host"},
        "overruns": snap.get("overruns", 0),
        "latency_ns": rows,
        "rule_findings": [f.as_dict() for f in diagnose(snap)],
    }


UNAVAILABLE = "[AI explanation unavailable"


def explain(snap: dict, client=None) -> str:
    """Return Claude's explanation, or the rule-based findings if it is unavailable.

    `client` is an anthropic.Anthropic-compatible object; tests pass a fake one.
    """
    summary = summarize(snap)
    try:
        import anthropic
    except ImportError:
        anthropic = None
    if client is None:
        if anthropic is None:
            return _fallback(summary, "anthropic SDK not installed (pip install anthropic)")
        try:
            client = anthropic.Anthropic()
        except Exception as e:                      # no credential at construction time
            return _fallback(summary, _why(e, anthropic))
    try:
        resp = client.beta.messages.create(
            model=MODEL,
            max_tokens=4000,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            thinking={"type": "adaptive"},
            output_config={"effort": "medium"},
            system=SYSTEM,
            messages=[{"role": "user", "content": json.dumps(summary)}],
        )
    except Exception as e:                          # typed SDK errors, named in _why()
        return _fallback(summary, _why(e, anthropic))

    if resp.stop_reason == "refusal":
        return _fallback(summary, "model declined")
    text = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text").strip()
    return text or _fallback(summary, "empty response")


def _why(e: Exception, anthropic) -> str:
    if anthropic is not None:
        if isinstance(e, anthropic.AuthenticationError):
            return "no valid Anthropic credential (set ANTHROPIC_API_KEY or run `ant auth login`)"
        if isinstance(e, anthropic.RateLimitError):
            return "rate limited, try again later"
        if isinstance(e, anthropic.APIStatusError):
            return f"API error {e.status_code}"
        if isinstance(e, anthropic.APIConnectionError):
            return "network unavailable"
    return f"{type(e).__name__}: {str(e)[:120]}"


def _fallback(summary: dict, why: str) -> str:
    lines = [f"{UNAVAILABLE}: {why}; showing rule-based findings]"]
    for f in summary["rule_findings"]:
        lines.append(f"- [{f['severity']}] {f['title']}: {f['detail']}")
    return "\n".join(lines)
