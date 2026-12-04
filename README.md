# qnx-pulse

[![host-tests](https://github.com/ozgundoganbatuhan-lang/qnx-pulse/actions/workflows/host-tests.yml/badge.svg)](https://github.com/ozgundoganbatuhan-lang/qnx-pulse/actions/workflows/host-tests.yml)

**See QNX message passing, priority inheritance and timer jitter as live latency histograms, and turn them into CI latency budgets.**

qnx-pulse has two parts:

1. **`qnx-pulse`**, a C program for **QNX 8.0**. It is a real-time probe and a **resource manager**. It measures
   `MsgSend()` round trips, `MsgSendPulse()` one-way delivery and periodic timer wake-up lateness. It does this in four
   scenarios: a priority-inheriting channel vs a `_NTO_CHF_FIXED_PRIORITY` channel, each with and without a
   medium-priority CPU hog on the same core. Client and server can be threads of one process or **two processes** that find
   each other with `name_attach()` / `name_open()` (`-x`). The results are published in the QNX path space:

   ```sh
   cat /dev/pulse/stats                 # human-readable table + verdict
   cat /dev/pulse/hist.json             # machine-readable histograms
   echo 'mode fixed' > /dev/pulse/ctl   # drive the experiment from any shell
   ```

2. **`pulseviz`**, a host tool in Python with no dependencies. It runs on macOS, Linux and Windows and offers a web dashboard, a terminal UI,
   rule-based diagnosis, an optional AI explanation and a **CI gate** that fails a build when a latency budget or a latency ratio is broken.
   It also has a built-in **simulator**, so you can try everything without QNX.

![dashboard replaying a real QNX 8.0 run](docs/screenshot-dashboard-qnx-qemu.png)

## New: from diagnosis to self-healing

qnx-pulse now closes the loop: it **finds** a priority inversion in a kernel trace, **fixes** it on a running target, and
**proves** the fix with before/after numbers from the same run.

**1. Inversion detector for any QNX kernel trace.** `pulseviz inversions` reads a `traceprinter` text dump (not only from
qnx-pulse), follows thread states, `MsgSend`/`MsgReceive`/`MsgReply` and priorities, and reports every episode in which a
high-priority client is blocked on a lower-priority server while a mid-priority thread holds the CPU: timestamps, duration,
the three threads, and a fix hint.

```sh
make inversions TRACE=my-trace.txt                         # or: python3 -m pulseviz inversions my-trace.txt --json
python3 -m pulseviz gate --trace my-trace.txt --max-inversions 0   # CI: exit 1 on any episode
python3 -m pulseviz web --source sim --trace my-trace.txt  # timeline panel (or drop a file on "Analyse a trace file...")
```

| Committed real trace (QNX 8.0, QEMU TCG) | Channel | MsgSend exchanges | Inversion episodes |
|---|---|---|---|
| `docs/evidence/trace-1-first-boost.txt` | inheriting | 2 | **0** |
| `docs/evidence/trace-2-inherit-load.txt` | inheriting, prio-20 hog | 2 | **0** |
| `docs/evidence/trace-3-fixed-load.txt` | `_NTO_CHF_FIXED_PRIORITY`, prio-20 hog | 2 | **2**: 215 µs and 5.64 ms (5.85 ms total) |

Both episodes name the client (tid 5, prio 40), the server stuck at prio 10 (tid 3) and the preempting hog (tid 4, prio 20), and
the hint *"remove `_NTO_CHF_FIXED_PRIORITY`, or run the server above priority 20"*. The committed dumps are filtered to the
qnx-pulse process; the detector says so when part of a wait has no visible CPU owner. `make gate` checks all three traces in CI.

**2. Self-healing supervisor.** `pulseviz heal` watches the live probe stream. When it sees the inversion pattern (fixed-priority
channel, hog on, server < hog < client, window median ≥ 3x the inheriting baseline of the same run) it applies a run-time
mitigation through the probe's own control path (`sweep 0; mode inherit`, the same as `echo 'mode inherit' > /dev/pulse/ctl`),
measures n/p50/p99 before and after, and logs a JSON **heal event** with a code-level recommendation (file and line):
*"ChannelCreate flags: remove `_NTO_CHF_FIXED_PRIORITY` at target/src/probe.c line 354"*.

```sh
python3 -m pulseviz heal --source tcp:127.0.0.1:7311 --inject --once --log heal.jsonl   # --inject: baseline, then the fault
python3 -m pulseviz web  --source tcp:127.0.0.1:7311 --heal     # heal marker + before/after card in the dashboard
make heal-sim                                                    # same flow on simulated data, no QNX
```

**Run on the real QNX 8.0 target** (QEMU TCG, three runs in a row, unedited output in `docs/evidence/heal-qnx-qemu-tcg.txt`,
events in `heal-qnx-qemu-tcg.jsonl`): every run detected and healed the inversion; median round trip
**3.41 ms → 163.8 µs (20.8x)**, **852 µs → 163.8 µs (5.2x)**, **4.19 ms → 147.5 µs (28.4x)**. A dashboard session is in
`docs/screenshot-self-healing-qnx-qemu.png` (4.72 ms → 213 µs, 22.2x). TCG caveat as everywhere in this README: read the
before/after ratios, not the absolute times; p99 rests on about 200 samples per window and is noisy.

Scope, honestly: the mitigation reroutes the client to the probe's inheriting channel, which works because qnx-pulse owns both
channels. In your own system the lasting fix is the source change the heal event names; a generic `SchedSet()` boost of a
foreign server is not implemented.

![self-healing on QNX 8.0 in QEMU: heal marker, before/after card, trace timeline](docs/screenshot-self-healing-qnx-qemu.png)

## Real results on QNX 8.0

Measured on **QNX 8.0.0 x86_64** (`uname -a`: `QNX qnxpulse 8.0.0 2026/10/30 x86pc x86_64`). The image was built with `mkqnximage --type=qemu` from
QNX SDP 8.0 and runs in **QEMU 8.2 with TCG** (software CPU emulation, 2 vCPUs, inside an Ubuntu 24.04 container on an Intel Mac).
Binaries were built with **qcc 12.2.0 `gcc_ntox86_64`** (zero warnings, see `docs/evidence/qnx-build.log`).
TCG is software emulation: every operation is far slower than on hardware and the tails contain host scheduling noise.
Read the **ratios between scenarios**, not the absolute values.

**Headline: under a prio-20 CPU hog, turning off priority inheritance (`_NTO_CHF_FIXED_PRIORITY`) makes the median `MsgSend()` round trip
22x slower** (median of three runs; the runs gave 18x, 24x and 22x). With QNX's default inheriting channel, the median stays in the
same histogram bucket with and without load (164 µs in two runs, 180 µs in the third).

`qnx-pulse -q -r 200 -S 10 -t 81`: two full sweep cycles, repeated **three times**, each recorded from the host over TCP
(`docs/runs/run-20261204-tcg-1proc-{1,2,3}.json`, full frame-by-frame recording of run 1 in `...-1proc-1.jsonl`). MsgSend RTT:

| scenario | samples per run | p50, run 1 / 2 / 3 | p99, run 1 / 2 / 3 |
|---|---:|---:|---:|
| inherit / idle | 3,521 / 3,177 / 2,986 | 163.8 / 163.8 / 180.2 µs | 1.70 / 1.70 / 1.70 ms |
| inherit / load (prio-20 hog) | 3,195 / 2,459 / 2,268 | **163.8 / 163.8 / 180.2 µs** | 1.31 / 1.70 / 1.44 ms |
| fixed priority / idle | 3,544 / 3,167 / 3,071 | 180.2 / 180.2 / 196.6 µs | 7.86 / 12.58 / 12.58 ms |
| fixed priority / load | 1,827 / 841 / 883 | **2.88 / 3.93 / 3.93 ms** | 50.33 / 117.44 / 117.44 ms |
| **fixed/load ÷ inherit/load** | | **18x / 24x / 22x** | 38x / 69x / 81x |

How far to trust each column:

- **p50 is the robust number.** It rests on hundreds to thousands of samples per scenario and moves by at most one histogram bucket
  (12.5 % wide) between runs. The spread of the p50 ratio over three runs is 18x to 24x.
- **p99 is indicative only.** In `fixed/load` it rests on the slowest 9 to 19 samples of a run, and under TCG those include host
  scheduling noise. The p99 ratio ranged from 38x to 81x across the three runs (24x in an earlier 90 s run), so quote it as "tens of times", not as a number.
- p99.9 is not reported: no scenario has enough samples for it.

### Two processes (`qnx-pulse -x`): `name_attach()` / `name_open()`

The same sweep with the servers in a **second process**, three runs (`docs/runs/run-20261204-tcg-2proc-{1,2,3}.json`). This is how
real QNX services are built: the client finds the server by name and the message crosses an address-space boundary.

| scenario | samples per run | p50, run 1 / 2 / 3 | p99, run 1 / 2 / 3 |
|---|---:|---:|---:|
| inherit / idle | 2,823 / 2,278 / 2,366 | 426.0 / 458.8 / 393.2 µs | 3.67 / 6.82 / 5.24 ms |
| inherit / load (prio-20 hog) | 1,920 / 1,223 / 1,509 | **426.0 / 491.5 / 426.0 µs** | 10.49 / 20.97 / 14.68 ms |
| fixed priority / idle | 1,230 / 1,016 / 1,036 | 491.5 / 589.8 / 524.3 µs | 75.50 / 58.72 / 41.94 ms |
| fixed priority / load | 609 / 472 / 433 | **4.72 / 5.24 / 3.93 ms** | 167.77 / 251.66 / 234.88 ms |
| **fixed/load ÷ inherit/load** | | **11x / 11x / 9x** | 16x / 12x / 16x |

Priority inheritance works across the process boundary exactly as it does between threads: with the inheriting channel the load
moves the median by at most 8 % (1.00x, 1.07x, 1.08x), and without inheritance the median is 9x to 11x slower. `pidin` shows the
server process's thread at 40f. The baseline round trip is about 2.6x longer than between threads (426 µs vs 164 µs); each round
trip now includes two address-space switches, which are probably expensive under software emulation. The pulse metric is not collected in this mode,
and the p99 caveat above applies even more here (5 to 7 samples above p99 in `fixed/load`).

### Kernel trace: the priority boost, event by event

`tracelogger` on the target recorded the scheduler's decisions (`docs/evidence/trace-priority-inheritance.md`). On the inheriting
channel the server thread waits at priority 10, and the event right after the client's `MsgSend` is the server **running at priority 40**:

```
1.206.682us CPU:00 THREAD:THRECEIVE pid:3526671 tid:2 priority:10 policy:1     <- server waits at prio 10
1.346.020us CPU:00 COMM:SND_MESSAGE rcvid:0x00040001 pid:3526671                <- prio-40 client sends
1.346.219us CPU:00 THREAD:THRUNNING pid:3526671 tid:2 priority:40 policy:1     <- server runs at prio 40
```

On the `_NTO_CHF_FIXED_PRIORITY` channel the same trace shows the inversion: the server becomes ready at priority 10, the prio-20
hog runs instead for 5.6 ms, and the prio-40 client gets its reply 5.81 ms after the send (138 µs in the inheriting case).

In a live session (`docs/evidence/qnx-console-session.png`), `echo 'mode inherit' > /dev/pulse/ctl` changed the median from 2.62 ms to
163.8 µs (16x; p99 from 58.72 ms to 1.18 ms). `pidin` shows the mechanism at rest: the inheriting server (base prio 10) is listed
at **40f**, the client's priority, while the fixed-priority server stays at 10f (`docs/evidence/pidin-qnx-pulse.txt`).

The codelab sample, a short C program (86 lines), shows the same effect (`docs/evidence/codelab-ping-qemu-tcg.png`):
inheriting + hog p50 **154 µs**, fixed + hog p50 **9.44 ms**.

The CI gate on the committed recording (`make gate`, also run by GitHub Actions): the ratio check
`--max-ratio inherit/load:inherit/idle --p50 2` passes (1.00x), and `--max-ratio fixed/load:inherit/load --p50 2` fails with exit code 1 (17.6x).

Evidence files: `docs/evidence/` (build log, console sessions as text and PNG, pidin output, kernel trace, AI explanation output) and `docs/runs/`.

## Try it in 60 seconds without QNX (simulated data)

No QNX hardware is needed for this part: Python 3 standard library only. **Everything in this section is SIMULATED** by a built-in
model of the experiment. The simulator models an ideal hardware-speed target, so its numbers (for example "1758x") are much larger than
the real QEMU measurements above and are **not** measurements. The dashboard marks them with an orange **SIMULATED** badge.

1. `make web` (or `cd host && python3 -m pulseviz web --source sim`), then open <http://127.0.0.1:8731>. The verdict reads *"collecting: run 'sweep 5' to compare inherit vs fixed under load"*.
2. Click **Sweep all 4 (5 s each)**. Within ~20 s all four scenarios fill the *MsgSend RTT* tail chart. The red **fixed/load** curve stays near 100 % out to milliseconds, the verdict turns red: *"PRIORITY INVERSION without inheritance: p99 RTT 9.00 ms vs 5120 ns (1758x)…"* (simulated; the numbers vary slightly), and Findings shows a critical *"Priority inversion: …x worse p99 without inheritance"* plus *"N missed periods"*.
3. In a second terminal: `cd host && python3 -m pulseviz gate --source sim --sweep --wait 20 --scenario fixed/load --p99 50us; echo $?` prints `FAIL fixed/load ipc p99: 9.00 ms (budget 50.0 us)` and exit code `1`. The same command with `--scenario inherit/load` prints `PASS inherit/load ipc p99: 5120 ns (budget 50.0 us)` and `0`.
4. To see **real** QNX data in the same dashboard without a target: `cd host && python3 -m pulseviz web --source file:../docs/runs/run-20261204-tcg-1proc-1.jsonl` (badge: *QNX 8.0 recording*; the experiment controls are off because the run is finished).

## Why

Robotics, medical and automotive control loops on QNX depend on a server answering a client *within a bound*.
QNX's answer is priority inheritance on message passing: a low-priority server that receives a message from a high-priority client
runs at the client's priority until it replies. Few teams measure it on their own target. qnx-pulse does it with one command.
One `sweep` shows the same server with and without inheritance while a medium-priority thread
competes for the CPU. The fixed-priority case slows down by an order of magnitude (classic priority inversion). The inheriting
channel stays flat. `pulseviz gate` then turns the measurement into a pass/fail check for CI.

A concrete case: a robotics stack ported from Linux to QNX keeps its habit of giving every server a fixed priority, and one
server ends up with `_NTO_CHF_FIXED_PRIORITY` on its channel. Nothing fails on the bench. With qnx-pulse in CI, the ratio gate
fails the build the day that flag appears, because the loaded median is no longer the idle median.

## Architecture

```
 QNX 8.0 target (QEMU x86_64 or hardware)                         host (macOS/Linux/Windows)
 ┌────────────────────────────────────────────────────────┐
 │ qnx-pulse                                               │
 │  client  FIFO 40 ──MsgSend──▶ chid[0] inherit ──▶ server 10 │  TCP 7311 (JSON lines,   ┌───────────────┐
 │          │  (cpu0)  └──────▶ chid[1] FIXED_PRIORITY ─▶ server 10 │──commands in both ways)──▶│ pulseviz web  │
 │          └─MsgSendPulse(ClockCycles stamp)──┘          │                           │ pulseviz tui  │
 │  load    FIFO 20  busy duty% of 10 ms (cpu0)           │  ssh: cat /dev/pulse/...  │ pulseviz gate │
 │  resmgr  /dev/pulse/{stats,hist.json,ctl}              │──────────────────────────▶│ pulseviz explain
 │  stream  TCP 7311                                      │                           └───────────────┘
 └────────────────────────────────────────────────────────┘
```

QNX-specific code (for reviewers):

| What | Where |
|---|---|
| `ChannelCreate(0)` vs `ChannelCreate(_NTO_CHF_FIXED_PRIORITY)`, `ConnectAttach(... _NTO_SIDE_CHANNEL ...)` | `target/src/probe.c` `probe_start()`, `client_main()` |
| Two-process mode (`-x`): `name_attach()` on our own channels via `dispatch_create_channel()`, `name_open()`, `_IO_CONNECT` and `_PULSE_CODE_DISCONNECT` handling, `posix_spawnp()` | `target/src/probe.c` `probe_server_process()`, `spawn_server()`, `server_main()` |
| Kernel event trace of the priority boost (`tracelogger`, `traceprinter`) | `docs/evidence/trace-priority-inheritance.md` |
| `MsgReceive` / `MsgReply` echo server, pulse decoding (`struct _pulse`, `_PULSE_CODE_MINAVAIL`) | `target/src/probe.c` `server_main()` |
| `MsgSendPulse()` stamped with `ClockCycles()`, `SYSPAGE_ENTRY(qtime)->cycles_per_sec` | `target/src/probe.c` |
| `ThreadCtl(_NTO_TCTL_RUNMASK)` CPU pinning, `SCHED_FIFO` priorities, `ClockPeriod()` | `target/src/probe.c` `pin_and_prio()`, `probe_set_tick()` |
| Resource manager: `dispatch_create`, `resmgr_attach`, `iofunc_read_verify`, `resmgr_msgget`, `_IO_SET_WRITE_NBYTES` | `target/src/resmgr.c` |
| qcc build (`-Vgcc_ntox86_64` / `-Vgcc_ntoaarch64le`, `-lsocket` for io-sock) | `target/Makefile` |

## Quick start: no QNX needed (simulated data)

```sh
make test                                     # C core unit tests + Python tests
make gate                                     # ratio gate on the committed real QNX recording
cd host
python3 -m pulseviz web --source sim          # http://127.0.0.1:8731 -> press "Sweep all 4"
python3 -m pulseviz tui --source sim          # terminal UI (m/l/s/r/q)
python3 -m pulseviz diagnose --source sim --wait 25 --sweep
```

Every view labels simulated data as **SIMULATED**.

## Build and run on QNX 8.0

| | |
|---|---|
| QNX version | QNX SDP 8.0 (QNX Everywhere, non-commercial license) |
| Toolchain | `qcc -Vgcc_ntox86_64` (GCC from SDP 8.0), GNU make |
| Target | QEMU x86_64, QNX 8.0.0 image built with `mkqnximage --type=qemu` (tested under TCG). Also builds for `aarch64le` (e.g. Raspberry Pi 4) with `make ARCH=aarch64le` |
| Host OS for the SDP | Ubuntu 22.04/24.04 or Windows 10/11. On macOS, use the provided Ubuntu 24.04 amd64 container (`scripts/qnx-env.sh`) |

```sh
# 1. build (in a QNX SDP 8.0 shell, or on macOS through the container)
source ~/qnx800/qnxsdp-env.sh && make -C target          # Linux host
scripts/qnx-env.sh make -C target                         # macOS host (colima/Docker)

# 2. boot a QNX 8.0 x86_64 target
#    Linux:  cd ~/qnx800/images/qemu/qemu && mkqnximage --run
#    macOS (Intel, no brew qemu): build an image, then run QEMU/TCG in the container
#            scripts/qnx-env.sh bash -c 'mkdir -p vm/img && cd vm/img && mkqnximage --type=qemu --arch=x86_64 --ssh-ident=none --build'
#            (add the binaries via vm/img/local/snippets/system_files.custom, see docs/SETUP.md)
#            IMG_DIR=vm/img scripts/run-qemu-docker.sh ; python3 scripts/qnx-console.py 'uname -a'
#    macOS with a native qemu (HVF, untested by us): IMG_DIR=... scripts/run-qemu-macos.sh

# 3. deploy and run (as root on the target)
scp -P 2222 target/build/x86_64/qnx-pulse root@127.0.0.1:/tmp/
/tmp/qnx-pulse -S 5                       # on the target: sweep the 4 scenarios, 5 s each
/tmp/qnx-pulse -x -S 5                    # same, with the servers in a second process (name_attach/name_open)
cat /dev/pulse/stats

# 4. watch from the host
cd host && python3 -m pulseviz web --source tcp:127.0.0.1:7311
```

`docs/SETUP.md` has the full step-by-step setup, including SDP installation and the macOS-specific path.

### Probe options

```
qnx-pulse [-r HZ] [-s BYTES] [-d DUTY%] [-m inherit|fixed] [-l] [-S SWEEP_S] [-c CPU]
          [-P client,load,server] [-k TICK_NS] [-p PORT] [-i MS] [-n] [-x] [-t SEC] [-o out.json] [-q]
```

`-x` starts a second `qnx-pulse` process that owns both server channels and registers them as `qnx-pulse-inherit` and
`qnx-pulse-fixed` under `/dev/name/local/`. The client connects with `name_open()`. The pulse metric is not collected in this mode.

Control language (`/dev/pulse/ctl`, TCP stream, dashboard buttons):
`mode inherit|fixed`, `load on|off`, `duty N`, `rate N`, `size N`, `sweep N`, `pause`, `resume`, `reset`, `quit`, `help`.

## Latency budgets in CI

`pulseviz gate` exits with code 1 when a budget is broken. It has two modes.

**Ratio mode (works on emulated targets too).** A ratio between two scenarios of the same run cancels out most of what an
emulator distorts, so it is the right check for QEMU in CI:

```sh
# on the target, in a test job:
/tmp/qnx-pulse -q -S 10 -t 81 -o /tmp/run.json
# on the host: with inheritance, load must not move the median
python3 -m pulseviz gate --source file:run.json --max-ratio inherit/load:inherit/idle --p50 2
# PASS inherit/load / inherit/idle ipc p50: 1.00x (163.8 us / 163.8 us, limit 2x)
```

CI runs exactly this on the committed QNX 8.0 recording `docs/runs/run-20261204-tcg-1proc-1.json`.
`.github/workflows/host-tests.yml` has five steps on every push and pull request: `make test`, two ratio gate steps and two trace gate steps.

| CI step | Command | Expected | Result on the committed recording |
|---|---|---|---|
| Latency gate, inherit ratio | `make gate-inherit` | PASS (exit 0) | `PASS inherit/load / inherit/idle ipc p50: 1.00x (163.8 us / 163.8 us, limit 2x)` |
| Latency gate, fixed-priority ratio | `make gate-fixed-must-fail` | FAIL, asserted | `FAIL fixed/load / inherit/load ipc p50: 17.60x (2.88 ms / 163.8 us, limit 2x)` |
| Trace gate, inheriting channel | `make gate-trace` | PASS (exit 0) | `PASS ...trace-1-first-boost.txt: 0 priority inversion episode(s) in 2 exchanges (limit 0)` (same for trace-2) |
| Trace gate, fixed-priority channel | `make gate-trace-must-fail` | FAIL, asserted | `FAIL ...trace-3-fixed-load.txt: 2 priority inversion episode(s) in 2 exchanges (limit 0), worst 5.64 ms` |

The second step is an expected failure: 17.6x is the build failure a team gets if someone adds `_NTO_CHF_FIXED_PRIORITY` to
a control-loop server. `scripts/expect-gate-fail.sh` checks that the gate exits with code 1 and prints that `FAIL` line, and
only then returns 0, so the job stays green while the inversion is detected and turns red if the gate ever stops detecting
it (or fails for another reason, such as a missing recording). `make gate` runs all four gate checks locally; no QNX is needed.

**Absolute mode (hardware targets).** On real hardware, budget the tail directly:

```sh
python3 -m pulseviz gate --source file:run.json --scenario inherit/load --metric ipc \
        --p99 50us --p999 200us --min-samples 5000
```

What emulation can and cannot tell you: QEMU shows the **mechanism** and the **ratios** (which thread runs, whether load moves the
median). It cannot give absolute latency budgets or trustworthy extreme tails; those need the real board.
For a file source, the gate judges the last frame of a recording.

## AI explanation (optional)

`python3 -m pulseviz explain --source file:run.json` (or the **Explain this run** button in the dashboard) sends **only aggregate
percentiles and the rule findings** to Claude and returns a short engineering explanation with QNX next steps. It needs
`pip install anthropic` and an Anthropic credential (`ANTHROPIC_API_KEY`). Without them it shows the rule-based findings instead.
A real output for the run above is in `docs/evidence/explain-output.txt`.

## Repository layout

```
target/       C sources for QNX 8.0, qcc Makefile, host unit tests of the portable core
host/         pulseviz (Python stdlib), tests
codelab/      15-minute codelab + sample programs (ping.c, pingdev.c)
scripts/      Ubuntu container for the SDP on macOS, QEMU launchers, serial console helper, demo script
docs/         setup guide, demo video script, screenshots
docs/runs/    recordings of real QNX 8.0 runs (JSON snapshots and one JSONL replay per mode)
docs/evidence/ build log, console sessions, pidin, kernel traces, heal run on QNX, AI explanation output
```

## License

MIT. See [LICENSE](LICENSE).
