# heldout_chain: a held-out test for `pulseviz fix` (round 5)

Written by the qnx-pulse authors **after the round-5 planner was frozen** (sha256 in
`docs/evidence/fix/round5-freeze.txt`), run live **once**. Not used to tune the catalog; not taken from any product.

Shape: a client-boost chain. Navigator (prio 45) → route service (prio 11, normal channel, so it inherits 45) → map-tile
service (prio 9) on a channel whose flags come from a `#define` (`_NTO_CHF_UNBLOCK | _NTO_CHF_FIXED_PRIORITY`); a prio-30
logger on the same CPU. The episode's waiter is the *boosted* route service, not the original client.

## Result (live, QNX 8.0.0 x86_64 in QEMU TCG, 5 Dec 2026): **NOT FIXED** (131 → 1 episodes)

`docs/evidence/fix/heldout_chain/` (unedited `fix-live.txt`, kernel traces, `report.json`).

- Attempt 1, `channel-inherit` (the flag removed inside the `#define`): 131 → **1** episode, p50 6.59 ms → 544 µs. Kept.
- Attempt 2: **NO-CANDIDATE**. The remaining episode (0.27 s into the run, 7.3 ms) is classified `late`: the tile
  service sat READY at 9 while the boosted route service waited, and reached 45 only when it got to `MsgReceive`. It is a
  start-up race (the first request arrived before the tile thread's first `MsgReceive`), and the catalog has no rule for
  it (a start-up barrier, or creating the server thread at its run priority, would be the fix). The gate decided FAIL;
  nothing is claimed.

## Round 6: dev case for the start-up rule (no longer a held-out result)

The round-5 failure was used to develop the `late-startup` classification and the `server-receive-ready` rule, so this
program is a **dev case** from now on. Round-5 evidence, unedited: `docs/evidence/fix/heldout_chain/round5-no-candidate/`.

- Live re-run of the loop (round-6 planner): **fixed**, 132 → 0 in 1 attempt (`channel-inherit`). The race did not occur
  in that run, so this run says nothing about the new rule.
- Race check (`scripts/race_check.py`, live, 8 runs per variant, interleaved): after `channel-inherit` alone, **6 of 8**
  runs showed a `late-startup` episode; with `server-receive-ready` added, **0 of 8** (all 8 traces with 0 episodes).
  Both patches were planned by the catalog from the recorded round-5 traces. `docs/evidence/fix/heldout_chain/race-check/`.
