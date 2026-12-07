# qnx-pulse: from a QNX kernel trace to a verified C fix

[![host-tests](https://github.com/ozgundoganbatuhan-lang/qnx-pulse/actions/workflows/host-tests.yml/badge.svg)](https://github.com/ozgundoganbatuhan-lang/qnx-pulse/actions/workflows/host-tests.yml)

**qnx-pulse finds priority inversions in QNX 8.0 kernel traces, patches the C source, rebuilds it with `qcc`, reruns it on
QNX under `tracelogger`, and keeps the patch only if the new kernel trace shows zero inversions.** The tool that proposes the
patch never decides whether it worked: the next kernel trace does.

![pulseviz fix: two_hop on QNX 8.0 in QEMU, 100 -> 5 -> 0 inversion episodes in 2 attempts](docs/screenshot-fix-loop-qnx-qemu.png)

**Why it matters.** Mars Pathfinder (1997) kept resetting because a semaphore lacked priority inheritance; the fix was one
creation flag. On QNX the same bug is one channel flag, `_NTO_CHF_FIXED_PRIORITY`, invisible in code review and visible only
under load. QNX runs in more than 275 million vehicles, ISO 26262-6 Annex D lists blocking of execution as an interference
fault, and a 100 Hz control loop has 10 ms for everything. Sources: [`docs/IMPACT.md`](docs/IMPACT.md).

## Try it (about 1 minute, no QNX needed)

```sh
git clone https://github.com/ozgundoganbatuhan-lang/qnx-pulse && cd qnx-pulse
make judge        # Python 3 standard library + a C compiler
make demo-web     # then open http://127.0.0.1:8731: one page with a recorded QNX run, its kernel trace and the Fix card
```

| Step of `make judge` | What you see | Data |
|---|---|---|
| `make test` | 803/803 C core checks (ASan/UBSan) + 99 Python tests | unit tests |
| `make fix-replay` | the fix loop on four training bugs: `two_hop` goes **100 → 5 → 0** inversion episodes in 2 attempts, with the diff | **REPLAY** of live QNX 8.0 runs, matched by source sha256 and labelled REPLAY |
| `make fix-replay-heldout` | the held-out bugs: each replay must reach its latest live verdict; first-contact failures are kept unedited next to them | **REPLAY** of live QNX 8.0 runs |
| `make race-check` | the start-up race repeated live 8 + 8 times: without the `server-receive-ready` patch 6/8 runs raced, with it 0/8 | recorded live QNX 8.0 runs |
| `make gate` | CI gates: PASS where inheritance is on, an asserted FAIL where it is off | real QNX 8.0 recordings and kernel traces |
| `make systemwide` | the detector on **unfiltered, system-wide** QNX 8.0 traces it was not written for | real QNX 8.0 traces |

The live loop is `make fix-live BUG=two_hop` (needs the QNX SDP and the QEMU target, about 95 s).

## Proof: the numbers

All on **QNX 8.0.0 x86_64 in QEMU with TCG** (software emulation): read ratios, not absolute times.

| What | Result | Evidence |
|---|---|---|
| **Training bugs** (written to develop the catalog) | | |
| `fixed_prio_channel` | 123 → 0 episodes in 1 attempt, program p99 13x better | `docs/evidence/fix/fixed_prio_channel/` |
| `mutex_no_inherit` | 4 → 0 in 1 attempt, p99 33x better | `docs/evidence/fix/mutex_no_inherit/` |
| `two_hop` | 100 → 5 → 0 in 2 attempts (the first patch exposed a mutex without inheritance that only the new trace could show), p99 26x better | `docs/evidence/fix/two_hop/` |
| `two_hop`, live take for the demo video (2026-12-07, `make fix-live BUG=two_hop FIXOUT=...`) | 57 → 3 → 0 in 2 attempts, p99 49.7x better: run-to-run variation under TCG, same two patches | `docs/evidence/fix/two_hop/live-2026-12-07/` |
| `prio_drop_server` (round 5: server lowers its own priority between `MsgReceive` and `MsgReply`) | 115 → 0 in 1 attempt (`server-keep-inherited-priority`), p99 21x better | `docs/evidence/fix/prio_drop_server/` |
| **Held-out bugs** (written after the planner was frozen, live, gate decides; first contact counts) | **round 4: 0/1 · round 5: 1/2 · round 6: 1/2** | `docs/evidence/fix/round5-freeze.txt`, `round6-freeze.txt` |
| `heldout_lock_factory` (round 5; 2 waiters at 35/22, holder 8, `PTHREAD_PRIO_NONE` passed to a lock factory) | **PASS**: 28 → 0 in 1 attempt (`mutex-prio-inherit` at the call site), p99 6.5x better | `docs/evidence/fix/heldout_lock_factory/` |
| `heldout_chain` (round 5; client-boost chain 45 → 11 → 9, flag inside a `#define`) | **FAIL**: 131 → **1**, then no candidate. The last episode is a start-up race (first request before the tile server's first `MsgReceive`, classified `late`); no catalog rule for it | `docs/evidence/fix/heldout_chain/round5-no-candidate/` |
| `heldout_resmgr` (round 6; resource manager on its own fixed-priority channel, flags from a helper, client uses `read()`) | **PASS**: 166 → 0 in 1 attempt, `read()` p99 21x better. Run 1 was invalid: the test program failed at `open()` and the loop wrongly called that CLEAN (tool bug, fixed) | `docs/evidence/fix/heldout_resmgr/` |
| `heldout_warmup` (round 6; worker pool created in a brace-less loop, 5 ms warm-up before the first `MsgReceive`) | **FAIL**: the new start-up rule fired correctly but its patch broke the build (the wait landed outside the loop). Re-test after the fix (not held out): 1 → 0 | `docs/evidence/fix/heldout_warmup/` |
| *Dev case:* `heldout_chain` after round 6 (its round-5 failure was used to build the start-up rule) | live re-run: 132 → 0 (the race did not occur); race check: **6/8** runs raced with the channel fix alone, **0/8** with `server-receive-ready` | `docs/evidence/fix/heldout_chain/race-check/` |
| `heldout_pipeline` (round 4) | round 4: **FAIL**, 44 episodes found, no patch proposed (the "already boosted" check compared the server's prio 12 with the first prio the trace saw, 10). Round 5, after fixing that check: 132 → 6 → 0 in 2 attempts (channel, then the mutex the new trace exposed), p99 34x better. A re-test, not a clean held-out result | `docs/evidence/fix/heldout_pipeline/` (round 4 in `round4-no-candidate/`) |
| Detector on a stock QNX 8.0 system, unfiltered | **0** inversions in 8,057 `MsgSend` exchanges and 80 mutex waits between `procnto`, `io-sock`, `devb-eide`, `pipe`, `slogger2`… | `docs/evidence/systemwide/` |
| Same system + one fixed-priority channel | 446 episodes, worst 18.37 ms, **all attributed to one client/server pair**, including stock prio-21 driver threads that also delayed it | same |
| `_NTO_CHF_FIXED_PRIORITY` under a prio-20 hog | median `MsgSend()` round trip 18x / 24x / 22x slower (three runs); inheriting channel stays at ~164 µs | `docs/runs/` |

Each number is pinned by a test or a gate in `make judge`.

## How it works

```
kernel trace ──▶ inversions.py (message + mutex episodes) ──▶ patch proposer ──▶ qcc for QNX 8.0
      ▲                                                                              │
      └── traceprinter ◀── tracelogger ◀── run on the QNX 8.0 target ◀───────────────┘
                gate --max-inversions 0 decides: keep, plan again, or revert
```

1. **Detector** (`pulseviz inversions`). Reads any `traceprinter` text dump, follows thread states, `MsgSend`/`MsgReceive`/`MsgReply`,
   `THMUTEX` waits and priorities, and reports every episode in which a high-priority thread waits on a lower-priority server
   or lock holder while a mid-priority thread holds the CPU: timestamps, the three threads, and a fix hint.
2. **Fix loop** (`pulseviz fix`). A deterministic catalog proposes a patch (remove `_NTO_CHF_FIXED_PRIORITY`,
   `PTHREAD_PRIO_NONE` → `PTHREAD_PRIO_INHERIT`, a priority ceiling, drop a priority change the server makes on itself
   between `MsgReceive` and `MsgReply`, or hold clients back until each server thread is RECEIVE-blocked, because QNX can
   boost a thread only after its first `MsgReceive` on the channel). Each rule needs its own evidence: per wait, the planner checks whether the holder
   reached the waiter's priority (`not-inherited`, `dropped`, `late`, `late-startup`), never the first priority the trace saw. The patch is built with `qcc`, run on the target under
   `tracelogger`, and judged by `gate --max-inversions 0` on the new trace. A patch that removes its target episodes but exposes
   others is kept and the next attempt is planned from the new trace ("IMPROVED · gate FAIL" in the Fix card).
3. **QNX-native probe** (`target/`). A real-time probe that is also a resource manager (`cat /dev/pulse/stats`), with message
   passing across processes via `name_attach()`/`name_open()`, `ClockCycles()`-stamped pulses, CPU pinning with `ThreadCtl`,
   and a self-healing supervisor that switches the channel through `/dev/pulse/ctl` and measures before/after.
4. **CI gates.** Latency ratios between scenarios (robust under emulation) and inversion counts fail a build.

**Where AI fits.** The default path has no LLM: the trace, not a model, decides. An optional Claude proposer
(`--proposer claude`) plugs into the same build → run → gate loop, so a model can suggest patches beyond the catalog while the
kernel trace still accepts or rejects them. It is tested with a mocked client only and was not used for any result above.

**QNX setup used:** QNX SDP 8.0 (non-commercial licence), `qcc 12.2.0 -Vgcc_ntox86_64`, target image from
`mkqnximage --type=qemu`, QEMU 8.2 with TCG in an Ubuntu 24.04 container on an Intel Mac. Also builds for `aarch64le`
(Raspberry Pi 4) with `make ARCH=aarch64le`. Step-by-step: [`docs/SETUP.md`](docs/SETUP.md).

## Honest limits

- **Emulation only.** Ratios between scenarios are reliable; absolute times are emulation times. No hardware numbers yet.
- **Training bugs and few held-out bugs.** Four programs the loop repairs were written by us to develop the catalog
  (`codelab/bugs/`). Held out, first contact: round 4 0/1, round 5 1/2, round 6 1/2 (**2 of 5** overall; n is small, and
  the same authors wrote the catalog and the tests). Each failure exposed a real tool bug that was fixed afterwards and is
  re-tested separately, never counted as held out. The catalog has five rules; priority changes made by another thread,
  servers outside the program and threads created by a library (`thread_pool_create`) have no rule.
- **Not judged:** waits on condvars and semaphores; sends to servers outside a filtered dump (counted as unresolved).
- **Replays are replays.** `make fix-replay` reuses recorded runs; anything not recorded for the exact source hash is reported
  as not verified.
- **Simulator.** `--source sim` exists so anyone can try the dashboard without QNX; its numbers are labelled SIMULATED.

## Video

A 2:24 demo recorded live on QNX 8.0 in QEMU (link in the Devpost entry); captions and the timed narration are in
`docs/video/final/`. A 3-page judge brief: [`docs/QNX-Judge-Brief.pdf`](docs/QNX-Judge-Brief.pdf).

## Details

- Every result table, the detector and the fix loop in depth, kernel-trace excerpts, build and run on QNX 8.0, CI budgets,
  repository layout: [`docs/DETAILS.md`](docs/DETAILS.md)
- Sources for the impact figures: [`docs/IMPACT.md`](docs/IMPACT.md)
- 15-minute codelab (Best Codelab bonus): [`codelab/CODELAB.md`](codelab/CODELAB.md)
- QNX SDK and target setup: [`docs/SETUP.md`](docs/SETUP.md)

## License

MIT, see [LICENSE](LICENSE). QNX is a trademark of BlackBerry Limited; the QNX SDP and target image are not included.
