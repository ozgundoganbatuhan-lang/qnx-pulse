"""Terminal UI (curses, stdlib only)."""
from __future__ import annotations

import curses
import math
import time

from .diagnose import diagnose
from .model import METRICS, SCENARIOS, bucket_lower, fmt_ns, scen_index
from .sources import Source

BARS = " ▁▂▃▄▅▆▇█"
HELP = "[m]ode  [l]oad  [s]weep  [r]eset  [+/-] rate  [1-3] metric  [q]uit"


def _hist_line(h, width: int, lo_idx: int, hi_idx: int) -> str:
    if not h.n or hi_idx <= lo_idx:
        return " " * width
    span = hi_idx - lo_idx + 1
    cols = [0] * width
    for i, c in h.buckets.items():
        if lo_idx <= i <= hi_idx:
            col = min(width - 1, (i - lo_idx) * width // span)
            cols[col] += c
    peak = max(cols) or 1
    out = []
    for c in cols:
        if c == 0:
            out.append(" ")
        else:   # log scale so the tail stays visible
            lvl = 1 + int((len(BARS) - 2) * math.log1p(c) / math.log1p(peak))
            out.append(BARS[min(lvl, len(BARS) - 1)])
    return "".join(out)


def run_tui(src: Source) -> None:
    curses.wrapper(_main, src)


def _main(scr, src: Source):
    curses.curs_set(0)
    scr.nodelay(True)
    curses.start_color()
    curses.use_default_colors()
    for i, col in enumerate((curses.COLOR_CYAN, curses.COLOR_GREEN, curses.COLOR_YELLOW,
                             curses.COLOR_RED, curses.COLOR_MAGENTA), start=1):
        curses.init_pair(i, col, -1)
    metric = "ipc"
    note = ""
    while True:
        key = scr.getch()
        snap = src.latest()
        cfg = snap.get("cfg", {}) if snap else {}
        cmd = None
        if key in (ord("q"), 27):
            return
        elif key == ord("m"):
            cmd = "mode " + ("inherit" if cfg.get("mode") == "fixed" else "fixed")
        elif key == ord("l"):
            cmd = "load " + ("off" if cfg.get("load") else "on")
        elif key == ord("s"):
            cmd = "sweep " + ("0" if cfg.get("sweep") else "5")
        elif key == ord("r"):
            cmd = "reset"
        elif key in (ord("+"), ord("=")):
            cmd = f"rate {min(20000, int(cfg.get('rate', 1000)) * 2)}"
        elif key == ord("-"):
            cmd = f"rate {max(1, int(cfg.get('rate', 1000)) // 2)}"
        elif key in (ord("1"), ord("2"), ord("3")):
            metric = METRICS[key - ord("1")]
        if cmd:
            ok, msg = src.send(cmd)
            note = f"{cmd} -> {msg}"

        scr.erase()
        h, w = scr.getmaxyx()
        _put(scr, 0, 0, " qnx-pulse ", curses.A_REVERSE | curses.A_BOLD)
        _put(scr, 0, 12, f" {src.status}"[: w - 13],
             curses.color_pair(3 if snap and snap.get("src") == "sim" else 2))
        if not snap:
            _put(scr, 2, 2, "waiting for data ...")
            scr.refresh()
            time.sleep(0.1)
            continue
        cur = scen_index(cfg.get("mode") == "fixed", bool(cfg.get("load")))
        _put(scr, 1, 0, (f" host {snap.get('host')}  up {snap.get('uptime_s', 0):.0f}s  "
                         f"mode={cfg.get('mode')} load={'on' if cfg.get('load') else 'off'} "
                         f"duty={cfg.get('duty')}% rate={cfg.get('rate')}Hz size={cfg.get('size')}B "
                         f"sweep={cfg.get('sweep')}s overruns={snap.get('overruns', 0)}")[:w - 1])
        _put(scr, 3, 0, f" {'scenario':<14}{'metric':<7}{'n':>9}{'p50':>11}{'p99':>11}{'p99.9':>11}{'max':>11}"[:w - 1],
             curses.A_BOLD)
        row = 4
        for i, name in enumerate(SCENARIOS):
            hh = snap["H"][i][metric]
            attr = curses.color_pair(i + 1) | (curses.A_BOLD if i == cur else 0)
            mark = ">" if i == cur else " "
            line = (f"{mark}{name:<14}{metric:<7}{hh.n:>9}{fmt_ns(hh.pct(.5)):>11}"
                    f"{fmt_ns(hh.pct(.99)):>11}{fmt_ns(hh.pct(.999)):>11}{fmt_ns(hh.max_ns):>11}")
            _put(scr, row, 0, line[:w - 1], attr)
            row += 1

        # histograms on a shared log axis
        nonempty = [i for s in snap["H"] for i in s[metric].buckets]
        if nonempty:
            lo, hi = min(nonempty), max(nonempty)
            width = max(10, w - 18)
            row += 1
            _put(scr, row, 0, f" histogram ({metric}, log time axis, log counts)", curses.A_DIM)
            row += 1
            for i, name in enumerate(SCENARIOS):
                _put(scr, row, 1, f"{name:<14}", curses.color_pair(i + 1))
                _put(scr, row, 16, _hist_line(snap["H"][i][metric], width, lo, hi), curses.color_pair(i + 1))
                row += 1
            _put(scr, row, 16, fmt_ns(bucket_lower(lo)))
            right = fmt_ns(bucket_lower(hi))
            _put(scr, row, max(16, 16 + width - len(right)), right)
            row += 1

        row += 1
        _put(scr, row, 0, " verdict: " + snap.get("verdict", ""), curses.A_BOLD)
        row += 1
        for f in diagnose(snap):
            if row >= h - 2:
                break
            col = {"critical": 4, "warn": 3, "ok": 2}.get(f.severity, 5)
            _put(scr, row, 1, f"[{f.severity}] {f.title}"[:w - 2], curses.color_pair(col))
            row += 1
        _put(scr, h - 2, 0, (" " + note)[:w - 1], curses.A_DIM)
        _put(scr, h - 1, 0, (" " + HELP)[:w - 1], curses.A_REVERSE)
        scr.refresh()
        time.sleep(0.1)


def _put(scr, y, x, text, attr=0):
    try:
        scr.addstr(y, x, text, attr)
    except curses.error:
        pass
