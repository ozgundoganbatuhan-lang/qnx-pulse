#!/bin/sh
# Expected-failure check for CI: the committed kernel trace of the _NTO_CHF_FIXED_PRIORITY
# channel contains priority inversion episodes, so `gate --max-inversions 0` MUST fail.
# Returns 0 only when the gate exits with code 1 AND prints its FAIL line.
# usage: scripts/expect-trace-gate-fail.sh <trace.txt>   (run from the repository root)
trace="$1"
out=$(cd host && python3 -m pulseviz gate --trace "../$trace" --max-inversions 0 2>&1)
rc=$?
echo "$out"
if [ "$rc" -eq 1 ] && echo "$out" | grep -q "^FAIL .*priority inversion episode"; then
    echo "OK: expected failure confirmed (trace gate exit 1 on the fixed-priority inversion)"
    exit 0
fi
echo "ERROR: the trace gate was expected to FAIL with exit 1, got exit $rc"
exit 1
