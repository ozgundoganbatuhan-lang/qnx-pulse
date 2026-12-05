"""pulseviz command line.

  python3 -m pulseviz web      --source sim            # dashboard on http://127.0.0.1:8731
  python3 -m pulseviz tui      --source tcp:127.0.0.1:7311
  python3 -m pulseviz dump     --source ssh:root@localhost:2222
  python3 -m pulseviz diagnose --source file:run.json
  python3 -m pulseviz explain  --source file:run.json   # optional Claude explanation
  python3 -m pulseviz gate     --source file:run.json --scenario inherit/load --p99 50us
  python3 -m pulseviz gate     --source file:run.jsonl --max-ratio inherit/load:inherit/idle --p50 2
  python3 -m pulseviz inversions trace.txt [--json]     # priority inversions in ANY traceprinter dump
  python3 -m pulseviz gate     --trace trace.txt --max-inversions 0
  python3 -m pulseviz web      --source sim --trace trace.txt   # adds the trace to the dashboard
  python3 -m pulseviz heal     --source tcp:127.0.0.1:7311 --inject --once   # detect, mitigate, prove
  python3 -m pulseviz web      --source tcp:127.0.0.1:7311 --heal            # same, inside the dashboard
  python3 -m pulseviz fix --src ../codelab/bugs/two_hop --target qemu   # trace -> C patch -> qcc -> new trace -> gate
  python3 -m pulseviz fix --src ../codelab/bugs/two_hop --target replay # same loop on the recorded QNX run
  python3 -m pulseviz web      --fix fix-report.json      # the Fix card: before/after timelines, diff, attempts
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
    p.add_argument("--trace", metavar="TRACE.txt",
                   help="traceprinter dump to show in the 'Inversions in this trace' panel")
    p.add_argument("--heal", action="store_true",
                   help="arm the self-healing supervisor (without it the dashboard only reports the pattern)")
    p.add_argument("--src", action="append", metavar="DIR",
                   help="C sources to scan for the code-level recommendation (default: target/src of this checkout)")
    p.add_argument("--fix", metavar="REPORT.json", help="report of `pulseviz fix` to show in the Fix card")
    p = sub.add_parser("tui", help="terminal UI"); add_src(p)
    p = sub.add_parser("heal", help="self-healing supervisor: detect the inversion, mitigate, measure before/after")
    add_src(p)
    p.add_argument("--dry-run", action="store_true", help="detect and report, send nothing")
    p.add_argument("--inject", action="store_true",
                   help="demo: take an inherit/load baseline, then switch the probe to the fixed-priority channel")
    p.add_argument("--once", action="store_true", help="exit after the first heal event")
    p.add_argument("--ratio", type=float, default=3.0, help="median ratio that counts as an inversion / as healed")
    p.add_argument("--min-samples", type=int, default=200, help="samples per window, before and after")
    p.add_argument("--timeout", type=float, default=120.0, help="give up after this many seconds")
    p.add_argument("--log", metavar="FILE.jsonl", help="append every heal event to this file")
    p.add_argument("--src", action="append", metavar="DIR",
                   help="C sources to scan for the code-level recommendation (default: target/src of this checkout)")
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
    p.add_argument("--trace", metavar="TRACE.txt", help="traceprinter dump to check with --max-inversions")
    p.add_argument("--max-inversions", type=int, metavar="N",
                   help="fail when the trace holds more than N priority inversion episodes (needs --trace)")
    p.add_argument("--min-us", type=float, default=0.0, help="with --trace: ignore episodes shorter than this")
    p.add_argument("--min-exchanges", type=int, default=1,
                   help="with --trace: fail when the trace has fewer completed MsgSend exchanges")
    p.add_argument("--wait", type=float, default=0.0)
    p.add_argument("--sweep", action="store_true")
    p = sub.add_parser("inversions", help="find priority inversions in a traceprinter text dump")
    p.add_argument("trace", help="text dump from traceprinter ('-' reads stdin)")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.add_argument("--timeline", action="store_true", help="with --json: include per-thread state segments")
    p.add_argument("--min-us", type=float, default=0.0, help="ignore episodes shorter than this many microseconds")
    p.add_argument("--cycles-per-sec", type=int,
                   help="clock rate, for dumps in the default traceprinter layout without a header")
    p.add_argument("--summary", action="store_true",
                   help="one block per inversion pattern (client/server pair) instead of one per episode; "
                        "use it for system-wide traces")
    p.add_argument("--pidin", metavar="PIDIN.txt",
                   help="`pidin -f anp` listing from the same target: labels pids with program names")
    p = sub.add_parser("fix", help="kernel trace -> C patch -> build -> run -> new trace -> gate (max 3 attempts)")
    p.add_argument("trace", nargs="?", help="traceprinter dump of the unpatched program "
                                            "(omit: capture it on the target first)")
    p.add_argument("--src", required=True, metavar="DIR", help="C sources of the program to patch (never modified)")
    p.add_argument("--target", default="auto",
                   help="auto | qemu (this repo's QNX 8.0 QEMU target) | replay[:DIR] (recorded live run) | none")
    p.add_argument("--proposer", default="catalog", choices=("catalog", "claude"),
                   help="catalog = deterministic patch catalog, no key (default); claude = optional, needs ANTHROPIC_API_KEY")
    p.add_argument("--max-attempts", type=int, default=3, choices=(1, 2, 3))
    p.add_argument("--seconds", type=float, default=1.5, help="run time of the program on the target")
    p.add_argument("--record", metavar="DIR", help="with a live target: store every build + trace for --target replay")
    p.add_argument("--report", metavar="FILE.json", help="write the full report (diffs, traces, timelines)")
    p.add_argument("--dry-run", action="store_true", help="diagnose and propose only: no build, no run (needs TRACE)")
    p.add_argument("--json", action="store_true", help="print the report as JSON")
    p = sub.add_parser("sim-server", help="simulated target on the real TCP protocol")
    p.add_argument("--port", type=int, default=7311); p.add_argument("--seed", type=int)

    a = ap.parse_args(argv)

    if a.cmd == "sim-server":
        from .sim import run_sim_server
        run_sim_server(a.port, a.seed)
        return 0

    if a.cmd == "fix":
        return _fix(a, ap)

    if a.cmd == "inversions" or (a.cmd == "gate" and (a.trace or a.max_inversions is not None)):
        from . import inversions as inv
        if a.cmd == "gate":
            if not a.trace or a.max_inversions is None:
                ap.error("gate: --trace and --max-inversions go together")
            if a.max_ratio or any((a.p50, a.p99, a.p999, a.max)):
                ap.error("gate: check a trace (--trace) and a recording (--source) in separate runs")
        try:
            res = inv.analyze_file(a.trace, min_us=a.min_us,
                                   cycles_per_sec=getattr(a, "cycles_per_sec", None),
                                   timeline=getattr(a, "timeline", False))
        except (OSError, inv.TraceError) as e:
            print(f"pulseviz: {a.trace}: {e}", file=sys.stderr)
            return 2
        if a.cmd == "gate":
            ok, lines = inv.gate(res, a.max_inversions, a.min_exchanges)
            print("\n".join(lines))
            return 0 if ok else 1
        if getattr(a, "pidin", None):
            try:
                inv.apply_names(res, inv.load_pidin_names(a.pidin))
            except OSError as e:
                print(f"pulseviz: {a.pidin}: {e}", file=sys.stderr)
                return 2
        if getattr(a, "summary", False):
            res["patterns"] = inv.summarize(res)
            print(json.dumps(res) if a.json else inv.report_summary(res))
        else:
            print(json.dumps(res) if a.json else inv.report(res))
        return 0

    trace = None
    if a.cmd == "web" and a.trace:
        from . import inversions as inv
        try:
            trace = inv.analyze_file(a.trace, timeline=True)
        except (OSError, inv.TraceError) as e:
            sys.exit(f"pulseviz: {a.trace}: {e}")

    fix = None
    if a.cmd == "web" and a.fix:
        try:
            with open(a.fix, encoding="utf-8") as f:
                fix = json.load(f)
        except (OSError, ValueError) as e:
            sys.exit(f"pulseviz: {a.fix}: {e}")

    src = open_source(a.source, record=a.record, seed=a.seed)
    try:
        if a.cmd == "web":
            from .heal import Healer
            from .web import run_web
            healer = Healer(src.send, dry_run=not a.heal or src.readonly, src_dirs=a.src)
            run_web(src, a.host, a.port, trace=trace, healer=healer, fix=fix)
            return 0
        if a.cmd == "heal":
            from .heal import Healer, run
            dry = a.dry_run or src.readonly
            if a.inject and dry:
                ap.error("heal: --inject needs a live source and no --dry-run")
            healer = Healer(src.send, dry_run=dry, ratio=a.ratio, min_samples=a.min_samples,
                            verify_samples=a.min_samples, src_dirs=a.src, log=a.log)
            if wait_first(src) is None:
                sys.exit(f"no data from source: {src.status}")
            print(f"pulseviz heal: {src.status}" + ("  [watch only]" if dry else "  [armed]"))
            return run(src, healer, inject=a.inject, once=a.once, timeout=a.timeout)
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


def _fix(a, ap) -> int:
    from . import fixer
    from . import inversions as inv
    trace_text = None
    if a.trace:
        try:
            with open(a.trace, encoding="utf-8", errors="replace") as f:
                trace_text = f.read()
        except OSError as e:
            print(f"pulseviz: {a.trace}: {e}", file=sys.stderr)
            return 2
    if a.dry_run:
        if trace_text is None:
            ap.error("fix --dry-run needs a TRACE")
        runner, why = None, "dry run"
    else:
        runner, why = fixer.make_runner(a.target, a.src, a.seconds, a.record)
        if runner is None and a.target != "none":
            print(f"pulseviz fix: no target ({why})", file=sys.stderr)
            if trace_text is None:
                return 2
            print("pulseviz fix: continuing without a target: the patch is proposed but NOT verified", file=sys.stderr)
        elif why not in ("ok", "no target"):
            print(f"pulseviz fix: {why}", file=sys.stderr)
    try:
        proposer = fixer.ClaudeProposer() if a.proposer == "claude" else fixer.CatalogProposer()
    except Exception as e:                      # no key / no SDK: say so, never fall back silently
        print(f"pulseviz fix: {e}", file=sys.stderr)
        return 2
    try:
        rep = fixer.run_fix(a.src, runner, proposer, trace_text, a.max_attempts,
                            log=(lambda m: print(m, file=sys.stderr)) if a.json else print)
    except (OSError, ValueError, inv.TraceError) as e:
        print(f"pulseviz fix: {e}", file=sys.stderr)
        return 2
    if a.report:
        with open(a.report, "w", encoding="utf-8") as f:
            json.dump(rep, f, indent=1)
    print(json.dumps(rep) if a.json else fixer.format_report(rep))
    return 0 if rep.get("status") in ("fixed", "clean") else 1


if __name__ == "__main__":
    sys.exit(main())
