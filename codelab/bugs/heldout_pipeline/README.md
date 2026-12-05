# heldout_pipeline: the round-4 held-out test for `pulseviz fix`

Written by the qnx-pulse authors after the round-4 catalog was frozen, as a held-out test; not taken from any product.

A three-stage pipeline (planner prio 50 → fusion service prio 12 → frame ring refilled by a lidar ingester prio 12,
telemetry encoder prio 25 on the same CPU), two channel flags (`_NTO_CHF_DISCONNECT | _NTO_CHF_FIXED_PRIORITY`), and the
`PTHREAD_PRIO_NONE` lock set up in a helper.

## Round 4 (live, 5 Dec 2026): NOT FIXED, the catalog failed

`docs/evidence/fix/heldout_pipeline/round4-no-candidate/` (unedited). The detector found 44 message-passing episodes
(worst 132 ms), but the catalog proposed nothing: it skipped the channel fix when the server looked "already boosted", and
it decided that by comparing the server's priority (12) with the first priority the trace saw for the thread (10, the
default before `pthread_setschedparam`).

## Round 5 (live, after the planner fix): FIXED in 2 attempts

The planner now decides per wait from the trace: did the server reach the client's priority while the client was blocked
(`not-inherited` / `dropped` / `late`)? `docs/evidence/fix/heldout_pipeline/`: 132 → 6 → 0 episodes. `channel-inherit` removed only
`_NTO_CHF_FIXED_PRIORITY` (kept `_NTO_CHF_DISCONNECT`), which exposed 6 mutex episodes in the new trace; `mutex-prio-inherit`
in the helper; gate PASS; p99 18.50 ms → 537 µs. Because the round-4 trace was used to diagnose the bug, this is a re-test, not a clean
held-out result.
