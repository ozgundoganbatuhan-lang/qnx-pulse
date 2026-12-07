# heldout_resmgr: a held-out test for `pulseviz fix` (round 6)

Written by the qnx-pulse authors **after the round-6 planner was frozen** (sha256 in
`docs/evidence/fix/round6-freeze.txt`). Not taken from any product.

Shape: a resource manager (`/dev/hk-<pid>/health`) whose dispatch layer runs on a channel the program creates itself;
the flags come from a helper and include `_NTO_CHF_FIXED_PRIORITY`. The priority-38 supervisor uses only the POSIX file
API (`read()`; no `MsgSend` in the source); the resource-manager thread runs at 7, a compaction thread at 24.

## Result

- **Run 1: invalid test.** The test program failed before its first request: `open()` of its own resource-manager
  path returned `ENOENT` (a process resolves its own mount points only with `_RESMGR_FLAG_SELF`). The frozen planner
  reported CLEAN for a program that printed no RESULT line, a tool bug, fixed after the round (now "error: nothing
  judged"). Unedited in `docs/evidence/fix/heldout_resmgr/run1-program-failed/`.
- **Run 2, same frozen planner, test program fixed (one flag, the bug unchanged): FIXED**, 166 → 0 episodes in 1 attempt
  (`channel-inherit`, the flag removed inside the helper); `read()` p99 14.46 ms → 682 µs. `docs/evidence/fix/heldout_resmgr/`.
