#!/bin/sh
# Held-out bugs (written after the catalog was frozen, run live once on QNX 8.0 under QEMU TCG):
# the replay of each recorded live run must reach the SAME verdict as the live run, pass or fail.
# Exit 0 only when every verdict matches. usage: scripts/expect-heldout.sh (from the repository root)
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
check heldout_pipeline FIXED 0
check heldout_lock_factory FIXED 0
check heldout_chain NOT-FIXED 1
exit $rc_all
