# Deliberate training bugs for `pulseviz fix`

The four training programs were written by the qnx-pulse authors **on purpose, with a priority inversion inside**, to
develop the patch catalog of `pulseviz fix`. They are not taken from any product. Each one pins its threads to CPU 0 and runs
a priority-40 control loop, a priority-10 helper and a priority-20 CPU hog, then prints one `RESULT` line.

The `heldout_*` programs were written **after** the catalog was frozen and run live once; they are listed separately below.

| Program | Bug | What the kernel trace shows | Catalog fix |
|---|---|---|---|
| `fixed_prio_channel/` | server channel created with `_NTO_CHF_FIXED_PRIORITY` | message-passing episodes: server READY at 10 while the hog (20) runs | `channel-inherit` (remove the flag) |
| `mutex_no_inherit/` | mutex created with `PTHREAD_PRIO_NONE` | mutex episodes: holder READY at 10 while the hog runs | `mutex-prio-inherit` |
| `two_hop/` | both: fixed-priority channel **and** a `PTHREAD_PRIO_NONE` mutex behind it | first only message episodes; after fixing the channel, mutex episodes appear | two attempts: `channel-inherit`, then `mutex-prio-inherit` |
| `prio_drop_server/` | normal channel, but the server calls `pthread_setschedprio(pthread_self(), 10)` between `MsgReceive` and `MsgReply` | message episodes classified `dropped`: the server reached 40, then ran at 10 | `server-keep-inherited-priority` |

| Held-out program | Shape | Live result |
|---|---|---|
| `heldout_pipeline/` (round 4) | 3-stage pipeline, `_NTO_CHF_DISCONNECT \| _NTO_CHF_FIXED_PRIORITY`, lock set up in a helper, server at prio 12 | round 4: **NO-CANDIDATE** (planner bug); round 5 re-test after the fix: fixed in 2 attempts |
| `heldout_lock_factory/` (round 5) | 2 waiters (35, 22), holder 8, `PTHREAD_PRIO_NONE` passed to a lock factory | **fixed**, 28 → 0 |
| `heldout_chain/` (round 5) | client-boost chain 45 → 11 → 9, flag inside a `#define` | **not fixed**, 131 → 1; the last episode is a start-up race with no catalog rule. Since round 6 a **dev case** for the `server-receive-ready` rule (see below) |
| `heldout_warmup/` (round 6) | worker pool with `PTHREAD_EXPLICIT_SCHED` at 8, 5 ms warm-up before the receive loop (in a helper), created in a brace-less loop | **not fixed**: right rule, but the patch broke the build (wait outside the loop); re-test after the fix: 1 → 0 |
| `heldout_resmgr/` (round 6) | resource manager on its own `_NTO_CHF_FIXED_PRIORITY` channel (flags from a helper), client uses `read()` | run 1 invalid (test program bug); run 2: **fixed**, 166 → 0 |

**Start-up races (`late-startup`, round 6).** QNX boosts a server thread for a channel only once it is associated with
it, at its first `MsgReceive()` (System Architecture, *Server boost*). A request sent earlier waits at the server's own
priority. The detector marks such a wait when the trace saw the server thread created and never RECEIVE-blocked before the
client blocked; the `server-receive-ready` rule then makes the creator wait (procfs `DCMD_PROC_TIDSTATUS`, at most ~2 s)
until each thread that reaches `MsgReceive`/`dispatch_block` is RECEIVE-blocked. It changes no priority, flag or policy.
On `heldout_chain` (dev case), repeated live 8 + 8 times: without the wait 6 of 8 runs raced, with it 0 of 8
(`make race-check`, `docs/evidence/fix/heldout_chain/race-check/`). Not covered: threads created by a library
(`thread_pool_create`), servers in another process, a `pthread_create()` split over several lines.

```sh
cd host
python3 -m pulseviz fix --src ../codelab/bugs/two_hop --target qemu      # live: QNX 8.0 QEMU target of this repo
python3 -m pulseviz fix --src ../codelab/bugs/two_hop --target replay    # no QNX: the recorded live run
qcc -Vgcc_ntox86_64 -O2 -Wall -o two_hop ../codelab/bugs/two_hop/main.c # build by hand
```

Note for anyone writing a similar test program: every thread pinned to CPU 0 must block now and then. A SCHED_FIFO thread
that spins forever on CPU 0 froze our QEMU (TCG) QNX 8.0 target, console included, until the VM was restarted.
