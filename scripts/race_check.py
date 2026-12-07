#!/usr/bin/env python3
"""Repeat a start-up race on the live QNX 8.0 target, with and without the `server-receive-ready` fix.

A start-up race does not show up in every run, so one live run proves nothing either way. This builds two
variants of one program with qcc, runs each N times under tracelogger (interleaved A, B, A, B, ...) and counts the
runs whose kernel trace holds a `late-startup` episode (a server thread boosted only at its first MsgReceive).

  A = the source after the patches the loop had accepted before the race was seen (planned from the recorded trace)
  B = A + the `server-receive-ready` patch, planned by the catalog from the recorded trace that showed the race

Both patches come from the planner, from recorded traces; nothing is hand-edited. Every trace is kept (gzip) with a
summary.json. Needs the SDP and the running QEMU target (see docs/SETUP.md).

  python3 scripts/race_check.py --bug heldout_chain --runs 6 --out docs/evidence/fix/heldout_chain/race-check
  python3 scripts/race_check.py --summary docs/evidence/fix/heldout_chain/race-check     # re-count, no QNX
"""
import argparse
import gzip
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "host"))
from pulseviz import fixer, inversions  # noqa: E402


def classify(trace: str) -> dict:
    res = inversions.analyze(trace)
    kinds: dict = {}
    for e in res["episodes"]:
        how = fixer._inheritance(e)
        kinds[how] = kinds.get(how, 0) + 1
    return {"episodes": res["inversions"], "exchanges": res["exchanges"], "inheritance": kinds,
            "worst_us": res["worst_inversion_us"]}


def variants(bug: str, before_trace: Path, race_trace: Path) -> dict:
    files = fixer.load_sources(REPO / "codelab" / "bugs" / bug)
    a = next(c for c in fixer.catalog_candidates(fixer.evidence(inversions.analyze_file(str(before_trace))), files))
    b = next(c for c in fixer.catalog_candidates(fixer.evidence(inversions.analyze_file(str(race_trace))), a.files)
             if c.fix_id == "server-receive-ready")
    return {"A": (a.fix_id, a.files), "B": (a.fix_id + " + " + b.fix_id, b.files)}


def summary(out: Path) -> dict:
    s = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    for v in ("A", "B"):
        runs = [r for r in s["runs"] if r["variant"] == v]
        raced = sum(1 for r in runs if r["inheritance"].get("late-startup"))
        clean = sum(1 for r in runs if r["episodes"] == 0)
        print(f"{v} ({s['variants'][v]['patches']}): {len(runs)} runs, {raced} with a late-startup episode, "
              f"{clean} with 0 episodes")
    return s


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--bug", default="heldout_chain")
    ap.add_argument("--before", help="recorded trace of the unpatched program (default: round-5 recording)")
    ap.add_argument("--race", help="recorded trace that showed the race (default: round-5 recording)")
    ap.add_argument("--runs", type=int, default=6, help="runs per variant")
    ap.add_argument("--seconds", type=float, default=1.5)
    ap.add_argument("--out", default=None)
    ap.add_argument("--summary", metavar="DIR", help="only re-count an existing race-check directory")
    a = ap.parse_args()
    if a.summary:
        summary(Path(a.summary))
        return 0
    rec = REPO / "docs" / "evidence" / "fix" / a.bug / "round5-no-candidate"
    before = Path(a.before) if a.before else rec / "trace-20940942acce.txt"
    race = Path(a.race) if a.race else rec / "trace-a90d25a77e34.txt"
    out = Path(a.out or REPO / "docs" / "evidence" / "fix" / a.bug / "race-check")
    out.mkdir(parents=True, exist_ok=True)
    runner = fixer.QemuRunner(seconds=a.seconds)
    ok, why = runner.available()
    if not ok:
        sys.exit(f"race_check: no live target ({why})")
    var = variants(a.bug, before, race)
    built = {}
    for v, (patches, files) in var.items():
        (out / f"variant-{v}.c").write_text(files["main.c"], encoding="utf-8")
        b = runner.build(files, f"rc-{a.bug}-{v}")
        if not b.ok:
            sys.exit(f"race_check: build of variant {v} failed:\n{b.log}")
        built[v] = b.artifact
    s = {"bug": a.bug, "uname": runner.uname(), "seconds": a.seconds,
         "variants": {v: {"patches": p, "sha256": fixer.source_hash(f)} for v, (p, f) in var.items()}, "runs": []}
    for i in range(a.runs):
        for v in ("A", "B"):
            r = runner.run(built[v], f"rc{v}{i}")
            if not r.ok:
                print(f"run {v}{i}: target run failed, skipped", file=sys.stderr)
                continue
            tf = f"trace-{v}{i}.txt.gz"
            with gzip.open(out / tf, "wt", encoding="utf-8") as g:
                g.write(r.trace)
            c = classify(r.trace)
            c.update({"variant": v, "run": i, "trace": tf, "output": fixer.parse_result(r.output)})
            s["runs"].append(c)
            print(f"{v}{i}: {c['episodes']} episode(s) {c['inheritance']}", flush=True)
            (out / "summary.json").write_text(json.dumps(s, indent=1) + "\n", encoding="utf-8")
    summary(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
