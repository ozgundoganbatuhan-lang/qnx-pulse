# Devpost submission draft: QNX Global Hackathon

> Draft only. Not submitted. Fill the `TODO` fields after the QNX build and the recording.
> Deadline: **December 15, 2026, 2:00 pm ET** (= 22:00 Türkiye time).

**Project name:** qnx-pulse

**Tagline:** From diagnosis to self-healing: find priority inversions in QNX kernel traces, fix them on a running target, and prove it with before/after latency.

**Category (pick one):** Developer Tooling & Host Tools

**Bonus prizes to enter:**
- Best Use of QNX-specific Technologies: native message passing, `_NTO_CHF_FIXED_PRIORITY` vs inheritance, resource manager, `ThreadCtl` runmask, `ClockCycles`, pulses
- Best Codelab/Tutorial: codelab URL https://github.com/ozgundoganbatuhan-lang/qnx-pulse/blob/main/codelab/CODELAB.md
  (a project can win only one bonus prize. Entering both is allowed.)

**Status:** builds and runs on QNX 8.0 (evidence below). Remaining: video, public repo, Devpost form.

**Repository:** https://github.com/ozgundoganbatuhan-lang/qnx-pulse (public, MIT license visible in the About section)

**Video (YouTube, public, < 3 min):** `TODO`

---

## Headline result (real QNX 8.0, not simulated)
On QNX 8.0.0 x86_64 (QEMU with TCG software emulation), with a prio-20 CPU hog on the same core, turning off priority inheritance
with `_NTO_CHF_FIXED_PRIORITY` makes the median `MsgSend()` round trip **22x slower** (median of three runs: 18x, 24x, 22x).
With the default inheriting channel the median stays in the same histogram bucket (~164 µs) with and without load.
p99 is 38x to 81x worse across the three runs; it rests on about ten to twenty samples per run and includes emulator noise, so we
quote it only as "tens of times". In two-process mode (`name_attach`/`name_open`) the same experiment gives 11x (three runs: 11x, 11x, 9x).
A kernel trace (`tracelogger`) shows the cause event by event: on the inheriting channel the server thread goes from priority 10 to 40 the moment the client sends; on the
fixed-priority channel it stays at 10 and the prio-20 hog runs for 5.6 ms while the prio-40 client waits
(`docs/evidence/trace-priority-inheritance.md`).

## From diagnosis to self-healing (real QNX 8.0, QEMU TCG)
- **Inversion detector for any `traceprinter` dump:** `pulseviz inversions trace.txt [--json]` follows thread states, MsgSend/Receive/Reply and
  priorities and reports each episode (start, duration, client/server/preemptor, fix hint). On the three committed real traces:
  inheriting channel **0 / 0** episodes, `_NTO_CHF_FIXED_PRIORITY` + hog **2 episodes (215 µs and 5.64 ms)**. `gate --trace ... --max-inversions 0`
  runs in CI; the dashboard shows the episodes on a per-thread timeline.
- **Self-healing supervisor:** `pulseviz heal` watches the live probe stream, recognises the inversion pattern, switches the probe to the
  inheriting channel at run time (`mode inherit` through `/dev/pulse/ctl`'s control path), measures before/after in the same run and logs a
  heal event with the source fix ("remove `_NTO_CHF_FIXED_PRIORITY` at target/src/probe.c line 354"). On the QNX 8.0 target, three runs:
  median **3.41 ms → 164 µs (21x), 852 µs → 164 µs (5x), 4.19 ms → 148 µs (28x)** (`docs/evidence/heal-qnx-qemu-tcg.txt`).
  TCG caveat: ratios, not absolute times. The run-time mitigation works because the probe owns both channels; in a real system the
  lasting fix is the named source change (a generic `SchedSet()` boost of a foreign server is not implemented).

## Inspiration
Picture a team porting a robot's control stack from Linux to QNX. On Linux every service had a fixed real-time priority, so
during the port someone creates the state server's channel with `_NTO_CHF_FIXED_PRIORITY` to "keep priorities the way they were".
Everything works on the bench. Weeks later a logging thread at a medium priority gets busy, and the prio-40 control loop starts
missing its period, because its request now waits behind work that is less important than itself. That is priority inversion, and
QNX's default (priority inheritance through message passing) would have prevented it. The bug is one flag, it is invisible in
code review, and it shows up only under load.

Few teams measure it on their own target. qnx-pulse does it with one command, and `pulseviz gate` keeps the measurement in CI: the
build fails on the commit that adds the flag, because the loaded median is no longer the idle median.

What emulation can and cannot measure: a QEMU target shows the mechanism and the ratios between scenarios reliably, but it cannot
give absolute latency budgets or trustworthy extreme tails. Those need the real board, and the same tool runs there (`ARCH=aarch64le`).

## What it does
- **On QNX 8.0:** `qnx-pulse` runs a prio-40 client, a prio-10 echo server on two channels (default inheriting vs
  `_NTO_CHF_FIXED_PRIORITY`) and an optional prio-20 CPU hog, all pinned to one core. It records `MsgSend()` round trips,
  `MsgSendPulse()` delivery and timer wake-up lateness into log-linear histograms.
- **Two-process mode (`-x`):** the servers run in a second process, register with `name_attach()`, and the client reaches them
  with `name_open()` + `MsgSend()`, the way real QNX services talk. Inheritance follows the message across the process boundary.
- It is a **resource manager**: `cat /dev/pulse/stats`, `cat /dev/pulse/hist.json`, `echo 'mode fixed' > /dev/pulse/ctl`.
- It streams JSON over TCP to **pulseviz** on the host: a web dashboard (tail/exceedance and distribution charts, percentile
  table, live controls), a terminal UI, rule-based diagnosis that names the QNX mechanism, an optional AI explanation
  (**Explain this run**), and a **CI gate** that fails a build when a budget is broken: absolute (`--p99 50us`, for hardware) or
  a ratio between scenarios (`--max-ratio inherit/load:inherit/idle --p50 2`, which also holds under emulation).
- **Inversion detector** for any QNX kernel trace (`pulseviz inversions`, `gate --max-inversions 0`, dashboard timeline).
- **Self-healing** (`pulseviz heal`, `web --heal`): detect the inversion on the live stream, mitigate at run time, measure before/after,
  log a heal event with a code-level fix; the dashboard shows a heal marker and a before/after card.
- A built-in simulator lets anyone try the host tool without QNX. It is always labelled SIMULATED.

## How we built it
C11 with qcc (`-Vgcc_ntox86_64`) against QNX SDP 8.0. Neutrino APIs: `ChannelCreate`, `ConnectAttach(_NTO_SIDE_CHANNEL)`,
`MsgSend/MsgReceive/MsgReply`, `MsgSendPulse`, `ClockCycles` + `SYSPAGE_ENTRY(qtime)`, `ThreadCtl(_NTO_TCTL_RUNMASK)`,
`ClockPeriod`, `name_attach`/`name_open` on channels we create ourselves (`dispatch_create_channel`), and the resource manager
framework (`dispatch_*`, `resmgr_attach`, `iofunc_*`, `resmgr_msgget`). `tracelogger`/`traceprinter` provided the kernel trace. The histogram, the
control language and the JSON/text renderers are portable C with host-side unit tests (803 checks, ASan/UBSan). The Python
model reimplements the bucket math and is cross-checked against the C output. Host tooling uses only the Python standard library.

**Where to verify the QNX connection:** `target/src/probe.c` (channels, pulses, runmask, priorities, `name_attach`/`name_open`),
`target/src/resmgr.c` (resource manager), `target/Makefile` (qcc), `docs/evidence/qnx-build.log` (qcc 12.2.0 gcc_ntox86_64 +
aarch64le, zero warnings), `docs/runs/` (six recorded runs streamed from the QNX 8.0 target, `"src":"qnx"`, `"host":"qnxpulse"`),
`docs/evidence/trace-priority-inheritance.md` (kernel trace), `docs/evidence/qnx-console-session.png` (`uname -a`,
`cat /dev/pulse/stats`, `echo 'mode inherit' > /dev/pulse/ctl`), `docs/evidence/pidin-qnx-pulse.txt`, and the video at 0:12-0:50.

**Real QNX 8.0 results (QEMU x86_64, TCG emulation; compare ratios, not absolute values).** Three runs of two sweep cycles each,
MsgSend RTT under a prio-20 CPU hog:

| | p50, run 1 / 2 / 3 | p99, run 1 / 2 / 3 |
|---|---:|---:|
| inheriting channel (QNX default) | 163.8 / 163.8 / 180.2 µs | 1.31 / 1.70 / 1.44 ms |
| `_NTO_CHF_FIXED_PRIORITY` | 2.88 / 3.93 / 3.93 ms | 50.33 / 117.44 / 117.44 ms |
| ratio | **18x / 24x / 22x** | 38x / 69x / 81x (noisy, see above) |

Two-process mode (`qnx-pulse -x`, server process registered with `name_attach`, client uses `name_open`), same load, three runs:
inheriting p50 426.0 / 491.5 / 426.0 µs, fixed-priority p50 4.72 / 5.24 / 3.93 ms, ratio **11x / 11x / 9x** (p99 ratio 16x / 12x / 16x).
With inheritance the load moves the median by at most 8 %. Recordings: `docs/runs/`.

**Simulated demo (not a measurement).** The 60-second judge test below uses the built-in simulator, which models an ideal
hardware-speed target. Its numbers (for example "1758x" on p99) are much larger than the real QEMU results above and are labelled
SIMULATED everywhere.

> **Judge 60-second test, SIMULATED data** (no QNX hardware needed: Python 3 standard library only)
> 1. `make web` (or `cd host && python3 -m pulseviz web --source sim`), then open <http://127.0.0.1:8731> → dashboard with an orange **SIMULATED** badge; the verdict reads *"collecting: run 'sweep 5' to compare inherit vs fixed under load"*.
> 2. Click **Sweep all 4 (5 s each)** → within ~20 s all four scenarios fill the *MsgSend RTT* tail chart; the red **fixed/load** curve stays near 100 % out to milliseconds, the verdict turns red: *"PRIORITY INVERSION without inheritance: p99 RTT 9.00 ms vs 5120 ns (1758x)…"* (simulated numbers, may vary slightly), and Findings shows a critical *"Priority inversion: …x worse p99 without inheritance"* plus *"N missed periods"*.
> 3. In a second terminal: `cd host && python3 -m pulseviz gate --source sim --sweep --wait 20 --scenario fixed/load --p99 50us; echo $?` → prints `FAIL fixed/load ipc p99: 9.00 ms (budget 50.0 us)` and exit code `1`; the same command with `--scenario inherit/load` prints `PASS inherit/load ipc p99: 5120 ns (budget 50.0 us)` and `0`.
> 4. Self-healing and the trace detector, still without a target: `make heal-sim` (SIMULATED: baseline, fault, mitigation, before/after) and `make inversions` (the real fixed-priority kernel trace: 2 episodes).
> 5. Real QNX data, still without a target: `make gate` (ratio gate on the committed recording), or replay it in the dashboard with `python3 -m pulseviz web --source file:../docs/runs/run-20261204-tcg-1proc-1.jsonl`.

## Build and run (QNX version, target, toolchain)
- QNX SDP 8.0 (QNX Everywhere), target **QEMU x86_64** (QNX 8.0 QEMU image), toolchain **qcc / gcc_ntox86_64**, GNU make.
- `source ~/qnx800/qnxsdp-env.sh && make -C target` → `scp target/build/x86_64/qnx-pulse root@<ip>:/tmp/` →
  on target `/tmp/qnx-pulse -S 5` → host `cd host && python3 -m pulseviz web --source tcp:<ip>:7311`.
- Full guide: `docs/SETUP.md`. No-QNX trial: `python3 -m pulseviz web --source sim`.

## Challenges we ran into
- Making the inversion *deterministic*: we had to pin all probe threads to one CPU, or the hog simply runs elsewhere.
- One consistent snapshot per `cat` from a resource manager whose data changes every millisecond (render at offset 0, cache per file).
- Measuring one-way pulse latency without shared memory: the 32-bit pulse value carries a wrap-safe `ClockCycles()` stamp.
- Developing from an Intel Mac: the SDP host tools run in an Ubuntu 24.04 amd64 container, and the QNX target runs in QEMU with TCG
  (software emulation) in the same container, because there is no nested KVM there. sshd crashes under TCG, so the serial console
  and the probe's own TCP stream became the workflow.
- Honest numbers under emulation: tails are noisy, so we repeated every sweep three times, report the spread, lead with the median
  and added a ratio-based gate.
- `name_attach()` creates its own channel, which cannot carry `_NTO_CHF_FIXED_PRIORITY`. We create the channel ourselves and hand
  it to `name_attach()` through `dispatch_create_channel()`.

## Accomplishments we're proud of
- One flag, one sweep, and a 22x difference in the median round trip, reproduced in three runs and visible in the kernel trace.
- The probe is usable without the host tool: anything that can `cat` a file can read it.
- Latency budgets as unit tests.
- A closed loop on a real QNX target: the supervisor finds the inversion, fixes it live and proves it (5x to 28x on the median, three runs).

## What we learned
- The mechanism is visible even through full software emulation. With inheritance, the median stays in the same histogram bucket
  (~164 µs) with and without load. Without it, the median is 22x slower.
- `pidin` and the kernel trace show priority inheritance directly: the inheriting server thread (base prio 10) runs at the client's
  priority 40 while it serves the message.
- Emulated targets have heavy tails (p99 is about 10x the median even when idle) and timer wake-ups snap to the 1 ms tick. pulseviz
  flags both, and absolute budgets must come from hardware.
- Practical: on an Intel Mac in 2026 the SDP host tools run fine in an Ubuntu amd64 container. QEMU must run under TCG there,
  and the image's sshd crashes under TCG `-cpu max`, so the serial console + the probe's TCP stream became the workflow.

## What's next
Raspberry Pi 4 numbers (`ARCH=aarch64le`) for absolute budgets, the pulse metric in two-process mode, a `SchedSet()`-based mitigation
for servers we do not own, running the detector on unfiltered system-wide traces, and a GitHub Action that boots a QEMU target and runs the gate on a fresh measurement instead of a recording.

## Built with
c, qnx-neutrino, qnx-sdp-8.0, qcc, resource-manager, name_attach, tracelogger, qemu, python, http.server, curses, github-actions, claude (optional explain)

## Project updated during the submission period?
New project, created December 2026.
