# heldout_warmup: a held-out test for `pulseviz fix` (round 6)

Written by the qnx-pulse authors **after the round-6 planner was frozen** (sha256 in
`docs/evidence/fix/round6-freeze.txt`), run live **once** by the frozen loop. Not taken from any product.

Shape: a start-up race in a different form from `heldout_chain`. A pool of two calibration workers is created with an
explicit scheduling attribute (`PTHREAD_EXPLICIT_SCHED`, `SCHED_RR`, priority 8) in a brace-less `for` loop; each worker
builds a lookup table (~5 ms of CPU) before its receive loop, which sits in a helper (`serve_corrections`). A priority-42
controller starts sending at once; a priority-25 telemetry thread runs. The channel itself inherits priority.

## Result

- **Held-out run (frozen planner): NOT FIXED.** Before: 1 episode, classified `late-startup` (worst 24.8 ms). The right
  rule fired (`server-receive-ready`), but it wrote the wait on a new line after the `pthread_create()` that is the body of
  the brace-less loop; the wait fell outside the loop and `qcc` rejected it. The gate never ran; the patch was reverted.
  Unedited in `docs/evidence/fix/heldout_warmup/round6-build-failed/`.
- **Re-test after the fix (not a held-out result):** the rule now writes `{ pthread_create(...); wait(...); }` on the
  call's own line. Live: 1 → 0 episodes in 1 attempt; max 29.70 ms → 792 µs (p99 barely moves: only the first request
  was hit). `docs/evidence/fix/heldout_warmup/`.
