#!/bin/sh
# Expected-failure check for CI: the committed recording contains the fixed-priority
# inversion, so the ratio gate fixed/load:inherit/load MUST fail.
# Returns 0 only when the gate exits with code 1 AND prints its FAIL line.
# usage: scripts/expect-gate-fail.sh <recording.json>   (run from the repository root)
rec="$1"
out=$(cd host && python3 -m pulseviz gate --source "file:../$rec" --min-samples 500 --max-ratio fixed/load:inherit/load --p50 2 2>&1)
rc=$?
echo "$out"
if [ "$rc" -eq 1 ] && echo "$out" | grep -q "^FAIL fixed/load / inherit/load"; then
    echo "OK: expected failure confirmed (gate exit 1 on the fixed-priority inversion)"
    exit 0
fi
echo "ERROR: the gate was expected to FAIL on fixed/load:inherit/load with exit 1, got exit $rc"
exit 1
