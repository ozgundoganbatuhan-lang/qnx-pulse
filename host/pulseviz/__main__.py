"""pulseviz command line.

  python3 -m pulseviz web      --source sim            # dashboard on http://127.0.0.1:8731
  python3 -m pulseviz tui      --source tcp:127.0.0.1:7311
  python3 -m pulseviz dump     --source ssh:root@localhost:2222
  python3 -m pulseviz diagnose --source file:run.json
  python3 -m pulseviz explain  --source file:run.json   # optional Claude explanation
  python3 -m pulseviz gate     --source file:run.json --scenario inherit/load --p99 50us
  python3 -m pulseviz gate     --source file:run.jsonl --max-ratio inherit/load:inherit/idle --p50 2
  python3 -m pulseviz sim-server --port 7311            # fake target speaking the TCP protocol
"""
from __future__ import annotations

import argparse
import json
import sys
import time

from . import __version__
from .model import METRICS, SCENARIOS, fmt_ns, strip_parsed
from .sources import open_source, wait_first


def _snapshot_after(src, seconds: float, sweep: bool):
    final = getattr(src, "final", None)
    if final is not None:               # a recording: judge its last frame, not its first
        return final()
    if sweep:
        src.send("reset; sweep 2")
    snap = wait_first(src)
    if snap is None:
        sys.exit(f"no data from source: {src.status}")
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        time.sleep(0.1)
    if sweep:
        src.send("sweep 0")
    return src.latest()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="pulseviz", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", action="version", version=f"pulseviz {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def add_src(p):
        p.add_argument("--source", default="sim",
                       help="sim | sim:SPEED | tcp:HOST:PORT | ssh:USER@HOST[:PORT] | file:PATH")
        p.add_argument("--record", help="append every snapshot to this JSONL file")
        p.add_argument("--seed", type=int, help="simulator seed")

    p = sub.add_parser("web", help="local web dashboard"); add_src(p)
    p.add_argument("--host", default="127.0.0.1"); p.add_argument("--port", type=int, default=8731)
    p = sub.add_parser("tui", help="terminal UI"); add_src(p)
    for name, h in (("dump", "print one snapshot as a table or JSON"),
                    ("diagnose", "rule-based findings"),
                    ("explain", "AI explanation (optional anthropic SDK)")):
        p = sub.add_parser(name, help=h); add_src(p)
        p.add_argument("--wait", type=float, default=0.0, help="collect for N seconds first")
        p.add_argument("--sweep", action="store_true", help="visit all 4 scenarios while waiting")
        if name == "dump":
            p.add_argument("--json", action="store_true")
    p = sub.add_parser("gate", help="CI latency budget check (exit 1 on violation)"); add_src(p)
    p.add_argument("--scenario", default="inherit/load", choices=SCENARIOS)
    p.add_argument("--metric", default="ipc", choices=METRICS)
    for k in ("p50", "p99", "p999", "max"):
        p.add_argument(f"--{k}", help=f"budget for {k}, e.g. 50us (with --max-ratio: a ratio, e.g. 2)")
    p.add_argument("--max-ratio", metavar="A:B",
                   help="compare scenario A against B, e.g. inherit/load:inherit/idle; "
                        "--p50/--p99/--max then limit percentile(A)/percentile(B)")
    p.add_argument("--min-samples", type=int, default=1000)
    p.add_argument("--wait", type=float, default=0.0)
    p.add_argument("--sweep", action="store_true")
    p = sub.add_parser("sim-server", help="simulated target on the real TCP protocol")
    p.add_argument("--port", type=int, default=7311); p.add_argument("--seed", type=int)

    a = ap.parse_args(argv)

    if a.cmd == "sim-server":
        from .sim import run_sim_server
        run_sim_server(a.port, a.seed)
        return 0

    src = open_source(a.source, record=a.record, seed=a.seed)
    try:
        if a.cmd == "web":
            from .web import run_web
            run_web(src, a.host, a.port)
            return 0
        if a.cmd == "tui":
            from .tui import run_tui
            run_tui(src)
            return 0

        snap = _snapshot_after(src, a.wait, a.sweep)
        if a.cmd == "dump":
            if a.json:
                print(json.dumps(strip_parsed(snap)))
            else:
                print(f"{'scenario':<14}{'metric':<7}{'n':>9}{'p50':>11}{'p99':>11}{'p99.9':>11}{'max':>11}")
                for i, name in enumerate(SCENARIOS):
                    for m in METRICS:
                        h = snap["H"][i][m]
                        if h.n:
                            print(f"{name:<14}{m:<7}{h.n:>9}{fmt_ns(h.pct(.5)):>11}{fmt_ns(h.pct(.99)):>11}"
                                  f"{fmt_ns(h.pct(.999)):>11}{fmt_ns(h.max_ns):>11}")
                print("verdict:", snap.get("verdict"))
                if snap.get("src") == "sim":
                    print("(SIMULATED data)")
            return 0
        if a.cmd == "diagnose":
            from .diagnose import diagnose
            for f in diagnose(snap):
                print(f"[{f.severity}] {f.title}\n    {f.detail}")
            return 0
        if a.cmd == "explain":
            from .ai import explain
            print(explain(snap))
            return 0
        if a.cmd == "gate":
            from .gate import check, check_ratio
            limits = {"p50": a.p50, "p99": a.p99, "p999": a.p999, "max": a.max}
            if a.max_ratio:
                ok, lines = check_ratio(snap, a.max_ratio, a.metric, limits, a.min_samples)
            else:
                ok, lines = check(snap, a.scenario, a.metric, limits, a.min_samples)
            print("\n".join(lines))
            return 0 if ok else 1
    finally:
        src.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
