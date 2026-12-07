#!/bin/sh
# Held-out bugs (written after the planner was frozen, run live on QNX 8.0 under QEMU TCG): the replay of each
# recorded live run must reach the SAME verdict as the live run. Exit 0 only when every verdict matches.
# Fresh held-out results, re-tests and dev cases are kept apart in README.md and codelab/bugs/README.md;
# the unedited failed runs stay in their round*/ subdirectories. usage: scripts/expect-heldout.sh (repo root)
rc_all=0
check() {  # bug expected-status expected-exit
    out=$(cd host && python3 -m pulseviz fix --src "../codelab/bugs/$1" --target replay 2>&1)
    rc=$?
    echo "$out" | grep -E "^  (attempt|FIXED|NOT-FIXED)"
    if [ "$rc" -eq "$3" ] && echo "$out" | grep -q "^  $2"; then
        echo "OK: $1 -> $2 (as live)"
    else
        echo "ERROR: $1 expected $2 (exit $3), got exit $rc"; rc_all=1
    fi
}
check heldout_lock_factory FIXED 0   # round 5 held-out, first contact
check heldout_resmgr FIXED 0         # round 6 held-out (frozen planner; run 2, after a setup bug in the test program)
check heldout_warmup FIXED 0         # round 6: re-test after the post-freeze fix (first contact: BUILD-FAILED)
check heldout_pipeline FIXED 0       # round 4 held-out, re-test in round 5 (first contact: NO-CANDIDATE)
check heldout_chain FIXED 0          # round 5 held-out (first contact: NOT-FIXED), dev case for the round-6 rule
exit $rc_all
