# heldout_lock_factory: a held-out test for `pulseviz fix` (round 5)

Written by the qnx-pulse authors **after the round-5 planner was frozen** (sha256 in
`docs/evidence/fix/round5-freeze.txt`), run live **once**. Not used to tune the catalog; not taken from any product.

Shape: one lock, two waiters at different priorities (35 and 22), a prio-8 holder (compactor), a prio-15 video encoder
in between. No message passing. The protocol is not in a `setprotocol` call: `main()` passes `PTHREAD_PRIO_NONE` to a
lock factory `make_lock(m, protocol)`.

## Result (live, QNX 8.0.0 x86_64 in QEMU TCG, 5 Dec 2026): **FIXED** in 1 attempt

`docs/evidence/fix/heldout_lock_factory/` (unedited `fix-live.txt`, kernel traces, `report.json`).
28 → 0 mutex episodes with `mutex-prio-inherit` (the argument at the call site became `PTHREAD_PRIO_INHERIT`);
program lock-wait p99 4.15 ms → 636 µs (6.5x).
