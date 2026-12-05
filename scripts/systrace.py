#!/usr/bin/env python3
"""Record an UNFILTERED, system-wide kernel trace on this repo's QNX 8.0 QEMU target and store it gzipped.

  python3 scripts/systrace.py stock 5     # stock QNX utilities only (find, pidin, ls -lR /dev, slog2info)
  python3 scripts/systrace.py mixed 6     # the same + qnx-pulse on a _NTO_CHF_FIXED_PRIORITY channel with its hog

Output: docs/evidence/systemwide/system-<mode>.txt.gz (unedited traceprinter output) and
system-<mode>.pidin.txt (pidin taken during the trace, for program names). Then:
  cd host && python3 -m pulseviz inversions ../docs/evidence/systemwide/system-mixed.txt.gz --summary \\
             --pidin ../docs/evidence/systemwide/system-mixed.pidin.txt
Needs the running target (scripts/run-qemu-docker.sh); uses the same serial console + file drop as `pulseviz fix`.
"""
import gzip
import shutil
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "host"))

from pulseviz.fixer import QemuRunner  # noqa: E402


def main() -> int:
    mode = sys.argv[1] if len(sys.argv) > 1 else "stock"
    secs = int(sys.argv[2]) if len(sys.argv) > 2 else 5
    if mode not in ("stock", "mixed") or not 2 <= secs <= 20:
        print(__doc__)
        return 2
    r = QemuRunner()
    ok, why = r.available()
    if not ok:
        print(f"target not available: {why}")
        return 1
    r._ensure_drop()
    shutil.copy2(REPO / "scripts" / "systrace-target.sh", r.xfer / "st.sh")
    tag = f"sys-{mode}"
    for ext in (".txt", ".pidin"):
        (r.xfer / f"{tag}{ext}").unlink(missing_ok=True)
    log = r._console(f"curl -s -o /tmp/st.sh http://10.0.2.2:8088/st.sh && sh /tmp/st.sh {tag} {secs} {mode}",
                     "@@SYSDONE@@", timeout=300)
    if f"@@SYSDONE@@ {tag} ok" not in log or not (r.xfer / f"{tag}.txt").exists():
        print(log[-2000:])
        return 1
    out = REPO / "docs" / "evidence" / "systemwide"
    out.mkdir(parents=True, exist_ok=True)
    with open(r.xfer / f"{tag}.txt", "rb") as f, gzip.open(out / f"system-{mode}.txt.gz", "wb", 9) as g:
        shutil.copyfileobj(f, g)
    shutil.copy2(r.xfer / f"{tag}.pidin", out / f"system-{mode}.pidin.txt")
    print(f"wrote {out / f'system-{mode}.txt.gz'} ({r.uname()})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
