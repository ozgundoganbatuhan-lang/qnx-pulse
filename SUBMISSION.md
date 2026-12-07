# Devpost submission text: QNX Global Hackathon

Paste-ready. Deadline: December 15, 2026, 2:00 pm ET.

## Impact

Mars Pathfinder kept resetting in 1997 because a semaphore lacked priority inheritance; the fix was one creation flag
(Reeves, JPL, 1997). On QNX the same bug is one channel flag, `_NTO_CHF_FIXED_PRIORITY`, and QNX runs in more than
275 million vehicles (QNX/Counterpoint, Dec 2025). ISO 26262-6 Annex D lists blocking of execution as an interference fault;
ros2_control gives a 100 Hz loop a 10 ms budget. On a real, unfiltered QNX 8.0 system trace, qnx-pulse found **0** inversions
in 8,057 stock exchanges; one bad channel produced **446** episodes, worst **18.37 ms** (emulated time), longer than a
whole 10 ms period. Sources and tests: `docs/IMPACT.md`.

**Project name:** qnx-pulse: from a QNX kernel trace to a verified C fix

**Tagline:** Finds priority inversions in QNX 8 kernel traces, patches the C source, rebuilds it with qcc, reruns it on QNX and accepts the fix only when the new trace shows zero inversions.

**Category (pick one):** Developer Tooling & Host Tools

**Bonus prizes to enter (both allowed; a project can win only one):**
- Best Use of QNX-specific Technologies: message passing and `_NTO_CHF_FIXED_PRIORITY` vs priority inheritance, mutex priority
  protocols, `tracelogger`/`traceprinter`, a resource manager (`/dev/pulse`), `name_attach`/`name_open`, `ThreadCtl` runmask,
  `ClockCycles`, pulses, procfs `DCMD_PROC_TIDSTATUS` (wait until a server thread is RECEIVE-blocked), `qcc`
- Best Codelab/Tutorial: https://github.com/ozgundoganbatuhan-lang/qnx-pulse/blob/main/codelab/CODELAB.md

**Repository:** https://github.com/ozgundoganbatuhan-lang/qnx-pulse (public, MIT)

**Video (YouTube, public, < 3 min):** see "Founder fills before submit" at the end

---

One flag, `_NTO_CHF_FIXED_PRIORITY`, turns off QNX's priority inheritance and makes a high-priority client wait behind a
medium-priority CPU hog. On a real QNX 8.0 target (QEMU x86_64, software emulation), that flag made the median `MsgSend()`
round trip 18x to 24x slower in three runs, and the kernel trace shows why, event by event. qnx-pulse measures this on the
target, detects every inversion episode in a `traceprinter` dump, and closes the loop with `pulseviz fix`: patch the source
(a deterministic catalog, no LLM), build with `qcc`, rerun under `tracelogger`, and keep the patch only if the new trace passes
`gate --max-inversions 0`. On our two-hop training bug it went from 100 to 5 to 0 episodes in two attempts, because the first fix
exposed a mutex without inheritance that only the new trace could show. **What sets it apart: the proposer never decides
success, the next kernel trace does, and the detector is checked on traces we did not write.** On an unfiltered, system-wide
trace of a stock QNX 8.0 system (8,057 message exchanges between QNX's own services) it reports zero inversions; add one
fixed-priority channel and all 446 episodes are attributed to that one client/server pair, including the stock prio-21 driver
threads (`io-sock`, `devb-eide`) that also delayed it. Judges can replay every recorded run without QNX: `make judge`.

## Judge path (about 1 minute, no QNX, Python 3 standard library + a C compiler)

```sh
git clone https://github.com/ozgundoganbatuhan-lang/qnx-pulse && cd qnx-pulse && make judge
```

| Step | Shows | Data |
|---|---|---|
| `make test` | 803/803 C core checks (ASan/UBSan) + 99 Python tests | unit tests |
| `make fix-replay` | trace → patch → verdict for 4 training bugs, with diffs | REPLAY of live QNX 8.0 runs, labelled |
| `make fix-replay-heldout` | the held-out bugs: each replay must reach its latest live verdict (first-contact failures kept unedited beside them) | REPLAY of live QNX 8.0 runs, labelled |
| `make race-check` | a start-up race repeated live 8 + 8 times: 6/8 runs raced without the `server-receive-ready` patch, 0/8 with it | recorded live QNX 8.0 runs |
| `make gate` | CI gates: PASS with inheritance, asserted FAIL without, PASS on the stock system-wide trace | real QNX 8.0 |
| `make systemwide` | detector on unfiltered system-wide traces, grouped by pattern, named via `pidin` | real QNX 8.0 |
| `make demo-web` | one dashboard page at http://127.0.0.1:8731: a recorded QNX run, its kernel trace (inversions hatched and tagged "INV") and the Fix card with before/after timelines + diff | recorded QNX 8.0 data |

Live version of the loop (needs SDP + the QEMU target): `make fix-live BUG=two_hop` (about 95 s).

## Results on QNX 8.0.0 x86_64 (QEMU TCG: read ratios, not absolute times)

**Fix loop, three deliberate training bugs we wrote (`codelab/bugs/`):**

| Bug | Attempts | Kernel-trace episodes | Program p99 |
|---|---|---|---|
| `fixed_prio_channel` | 1 (`channel-inherit`) | 123 → 0 | 13x better |
| `mutex_no_inherit` | 1 (`mutex-prio-inherit`) | 4 → 0 | 33x better |
| `two_hop` | 2 (channel, then the mutex the new trace exposed) | 100 → 5 → 0 | 26x better |

**Detector on traces we did not write (unfiltered, system-wide, `docs/evidence/systemwide/`):**

| Trace | MsgSend exchanges | Mutex waits | Episodes |
|---|---:|---:|---:|
| stock QNX 8.0 utilities and services, 5 s | 8,057 | 80 | **0** |
| the same + one `_NTO_CHF_FIXED_PRIORITY` channel, 6 s | 9,372 | 98 | 446, **1 pattern**, preempted by the program's prio-20 hog and stock prio-21 threads of `io-sock`, `io-usb-otg`, `procnto`, `devb-eide` |

The unfiltered trace also exposed a bug in our own detector (multi-CPU dumps are not globally time-ordered, so inverted
time could exceed the exchange); it is fixed and covered by a regression test.

**Measurement:** under a prio-20 hog, `_NTO_CHF_FIXED_PRIORITY` makes the median `MsgSend()` round trip **18x / 24x / 22x**
slower (three runs); with the inheriting channel the median stays at ~164 µs with and without load. Across processes
(`name_attach`/`name_open`): 11x / 11x / 9x. A `tracelogger` excerpt shows the server boosted from 10 to 40 on the inheriting
channel and stuck at 10 for 5.6 ms on the fixed one. p99 is quoted only as "tens of times" (few samples, emulator noise).

**Self-healing (`pulseviz heal`):** on the live stream it detects the pattern, switches the probe to its inheriting channel
through `/dev/pulse/ctl`, measures before/after (5x to 28x on the median, three runs) and names the source line to change.

## Inspiration
A team ports a robot's control stack from Linux to QNX. To "keep priorities the way they were", someone creates a server
channel with `_NTO_CHF_FIXED_PRIORITY`. Nothing fails on the bench; weeks later a busy logging thread makes the prio-40 control
loop miss its period. The bug is one flag, invisible in code review, and shows up only under load. We wanted a tool that finds
it in the kernel trace, fixes it, and proves the fix on the target.

## How we built it
C11 with `qcc -Vgcc_ntox86_64` against QNX SDP 8.0. Probe: `ChannelCreate`, `ConnectAttach(_NTO_SIDE_CHANNEL)`,
`MsgSend/MsgReceive/MsgReply`, `MsgSendPulse` stamped with `ClockCycles()`, `ThreadCtl(_NTO_TCTL_RUNMASK)`, `ClockPeriod`,
`name_attach`/`name_open` on our own channels (`dispatch_create_channel`), and the resource manager framework (`/dev/pulse`).
Host: Python standard library only. The detector replays thread states, `MsgSend`/`MsgReceive`/`MsgReply` and `THMUTEX`
waits from any `traceprinter` dump. The fix loop drives the QEMU target through its serial console; the target fetches each
binary with its own `curl`, runs it under `tracelogger` and uploads the `traceprinter` dump. Every live run is recorded by
source sha256, so `make fix-replay` reproduces the verdicts without QNX and reports anything unrecorded as not verified.

**Where to verify the QNX connection:** `target/src/probe.c`, `target/src/resmgr.c`, `target/Makefile`,
`docs/evidence/qnx-build.log` (qcc 12.2.0, zero warnings), `docs/evidence/fix/<bug>/` (live fix runs with unedited traces),
`docs/evidence/systemwide/` (unfiltered traces + `pidin`), `docs/runs/` (six recorded probe runs), `docs/evidence/qnx-console-session.png`.

## Challenges we ran into
- A SCHED_FIFO thread pinned to CPU 0 that never blocks froze the whole QEMU/TCG target, console included.
- No working sshd under TCG: binaries and traces move through the target's own `curl` and a file drop.
- `name_attach()` creates its own channel, which cannot carry `_NTO_CHF_FIXED_PRIORITY`; we pass ours through `dispatch_create_channel()`.
- Honest numbers under emulation: every sweep repeated three times, medians first, a ratio-based gate.
- Multi-CPU trace dumps are ordered per CPU buffer; the system-wide trace made us clamp each episode to its own window.

## Accomplishments we're proud of
- A closed loop on a real QNX target where the kernel trace, not the tool, accepts the patch: 100 → 5 → 0 on `two_hop`.
- Zero false positives on 8,057 exchanges between stock QNX services, and correct attribution when one bad channel is added.
- The probe is usable without the host tool: anything that can `cat` a file can read it.

## What we learned
- Priority inheritance is visible directly in the kernel trace and in `pidin` (the server listed at 40f while serving).
- Fixing one inversion can reveal the next one; the plan has to come from the new trace, not the old one.
- QNX can boost a server thread only after its first `MsgReceive()` on the channel (that is when the thread becomes
  associated with it). A request sent during start-up waits at the server's own priority: a race that shows up in some runs
  only, so we measure it over repeated live runs instead of trusting one.
- Emulated targets show mechanisms and ratios; absolute budgets need hardware.

## Honest limits
- QEMU with TCG only; no hardware numbers yet (`make ARCH=aarch64le` builds for a Raspberry Pi 4).
- Fix loop results, training and held-out kept apart (live, QNX 8.0 QEMU TCG; the kernel-trace gate decides):

  | Set | Bug | Result |
  |---|---|---|
  | training | `fixed_prio_channel`, `mutex_no_inherit`, `two_hop`, `prio_drop_server` | 4/4 fixed (123→0, 4→0, 100→5→0, 115→0) |
  | held-out, round 4 | `heldout_pipeline` | **failed**: 44 episodes found, no patch proposed (the "already boosted" check used the first priority the trace saw) |
  | held-out, round 5 (planner frozen first, each run once) | `heldout_lock_factory` | **fixed**, 28→0 in 1 attempt |
  | held-out, round 5 | `heldout_chain` | **failed**: 131→1, then no candidate (start-up race, `late` boost, no catalog rule) |
  | held-out, round 6 (planner frozen first) | `heldout_resmgr` | **fixed**, 166→0 in 1 attempt (run 2: run 1 was invalid, the test program failed at `open()` and the loop wrongly said CLEAN; tool bug fixed) |
  | held-out, round 6 | `heldout_warmup` | **failed**: the new start-up rule fired, but its patch broke the build (wait placed outside a brace-less loop) |
  | re-test after the fix | `heldout_pipeline` | fixed, 132→6→0 in 2 attempts (not a clean held-out result: its round-4 trace was used to diagnose) |
  | re-test after the fix | `heldout_warmup` | fixed, 1→0 in 1 attempt (not a clean held-out result) |
  | dev case (round-5 failure used to build the rule) | `heldout_chain` | live re-run 132→0 (race absent); race check: 6/8 runs raced with the channel fix alone, 0/8 with `server-receive-ready` |

  Held-out so far: **2 of 5** fixed on first contact. n is small and the same authors wrote catalog and tests. Evidence:
  `docs/evidence/fix/<bug>/`, freeze hashes in `docs/evidence/fix/round5-freeze.txt` and `round6-freeze.txt`. Condvar and
  semaphore waits are not judged.
- The optional Claude patch proposer is tested only with a mocked client and was not used for any result above; the optional
  AI explanation (`explain`) only summarises a run and is not part of any verdict.

## What's next
Raspberry Pi 4 numbers, more catalog entries (condvars, priority changes made by another thread, library thread pools), and a GitHub Action
that boots a QEMU target and runs the fix loop on every pull request.

## Built with
c, qnx-neutrino, qnx-sdp-8.0, qcc, tracelogger, traceprinter, resource-manager, name_attach, qemu, python, http.server, curses, github-actions, claude (optional, not used for published results)

## Project updated during the submission period?
New project, created December 2026.

---

## Founder fills before submit
Paste-ready final text: kept outside the repo. Rules and steps: `docs/SUBMIT-CHECKLIST.md`.
- [ ] Upload `docs/video/final/qnx-pulse-v1.mp4` (2:24, recorded live on QNX 8.0 in QEMU, synthetic narration disclosed) to YouTube as Public, with `qnx-pulse-v1.srt` as English captions.
- [ ] Paste the YouTube URL into the Devpost form; pick Developer Tooling & Host Tools; codelab URL; both bonus prizes; rules box; Submit before 15 Dec 2026, 2:00 pm ET.
