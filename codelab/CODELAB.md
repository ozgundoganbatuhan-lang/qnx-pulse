# Codelab: Measure priority inversion on QNX 8.0 in 15 minutes

**You will build:** a short C program (86 lines) that times `MsgSend()` round trips, turns a priority inversion on and off with one channel
flag, then exposes live data as a file through a resource manager. The target is a QNX 8.0 x86_64 VM in QEMU.

**You will learn**
- how QNX synchronous message passing works (`ChannelCreate`, `ConnectAttach`, `MsgSend`, `MsgReceive`, `MsgReply`)
- what *priority inheritance* on a channel does, and how `_NTO_CHF_FIXED_PRIORITY` turns it off
- how to time code with `ClockCycles()` and pin threads with `ThreadCtl(_NTO_TCTL_RUNMASK)`
- how to publish data in the path space with a minimal resource manager (`/dev/ping`)

**You need:** QNX SDP 8.0 (free QNX Everywhere license), a Linux or Windows x86_64 host (or an Intel Mac with Docker, see
`docs/SETUP.md`), and QEMU. Steps 1 to 5 need only the three files in `codelab/code/` (`ping.c`, `pingdev.c`, `Makefile`):
copy that folder anywhere and work there. Steps 6 and 7 use the rest of the repository and are optional.

| Step | Topic | Time |
|---|---|---|
| 1 | Boot a QNX 8.0 target in QEMU | 3 min |
| 2 | Ping a server with message passing | 3 min |
| 3 | Add a CPU hog and watch the inversion | 3 min |
| 4 | Fix it with one flag | 1 min |
| 5 | Publish data with a resource manager | 3 min |
| 6 | See it as histograms (qnx-pulse, optional) | 2 min |
| 7 | From diagnosis to self-healing (optional) | 3 min |
| | Troubleshooting | |

---

## Step 1: Boot a QNX 8.0 target (3 min)

In a QNX SDP 8.0 shell:

```sh
source ~/qnx800/qnxsdp-env.sh
cd ~/qnx800/images/qemu/qemu        # QEMU quickstart image (QSC package com.qnx.qnx800.quickstart.qemu)
mkqnximage --run                    # this terminal becomes the serial console
```

In a second terminal, `mkqnximage --getip` prints the target address. Log in on the console as `root` (password `root`).

> **No quickstart image?** Build a minimal one with `mkdir img && cd img && mkqnximage --type=qemu --arch=x86_64 --build`.
> **On an Intel Mac (no KVM):** `IMG_DIR=vm/img scripts/run-qemu-docker.sh`, then `python3 scripts/qnx-console.py 'uname -a'`
> (see `docs/SETUP.md`). All numbers below were measured this way, under QEMU TCG (software CPU emulation).

Check that you are on QNX:

```sh
uname -a          # QNX ... 8.0.x ... x86_64
pidin info        # CPUs, memory, and the version of procnto (the microkernel + process manager)
```

## Step 2: Ping a server with message passing (3 min)

QNX IPC is **synchronous**. A client calls `MsgSend()` and becomes *SEND-blocked*. The server's `MsgReceive()` picks the message
up (the client is now *REPLY-blocked*), and `MsgReply()` unblocks the client. Open `codelab/code/ping.c`. The core is:

```c
chid = ChannelCreate(fixed ? _NTO_CHF_FIXED_PRIORITY : 0);         // server's channel
int coid = ConnectAttach(0, 0, chid, _NTO_SIDE_CHANNEL, 0);       // client's connection

// server thread, priority 10
rcvid_t rcvid = MsgReceive(chid, buf, sizeof buf, NULL);
MsgReply(rcvid, EOK, buf, sizeof buf);

// client thread, priority 40
uint64_t c0 = ClockCycles();
MsgSend(coid, msg, sizeof msg, reply, sizeof reply);
ns = (ClockCycles() - c0) * 1e9 / SYSPAGE_ENTRY(qtime)->cycles_per_sec;
```

Every thread calls `ThreadCtl(_NTO_TCTL_RUNMASK, (void*)1)`, so all of them compete for **CPU 0**. That makes the scheduler's
decisions visible in the numbers.

Build on the host and copy the programs to the target:

```sh
cd codelab/code
make                                   # qcc -Vgcc_ntox86_64 -O2 -Wall -o ping ping.c ; same for pingdev
scp ping pingdev root@<target-ip>:/tmp/
```

No `make`? The two commands are `qcc -Vgcc_ntox86_64 -O2 -o ping ping.c` and `qcc -Vgcc_ntox86_64 -O2 -o pingdev pingdev.c`.
No ssh on your target? See *Troubleshooting* for how to put the files into the image instead.

Run on the target:

```sh
/tmp/ping
# inheriting channel, hog off: p50 161713 ns  p99 767794 ns  max 2742658 ns   (measured: QEMU TCG emulation)
```

With full CPU emulation (QEMU TCG) a round trip costs ~160 µs. Expect far less with KVM or on hardware; each round trip includes two context switches.

## Step 3: Add a CPU hog and watch the inversion (3 min)

`ping fixed hog` creates the channel with `_NTO_CHF_FIXED_PRIORITY` and starts a **priority-20** thread that burns 9 ms of every 10 ms
on CPU 0:

```sh
/tmp/ping fixed hog
# fixed-priority channel, hog on: p50 9437765 ns  p99 95297588 ns  max 256785844 ns   (measured)
```

For a fair comparison, also run the fixed-priority channel *without* the hog:

```sh
/tmp/ping fixed
# fixed-priority channel, hog off: p50 285279 ns  p99 3992356 ns  max 35961850 ns   (measured)
```

Without a competitor the flag costs little. With the hog, the median grows about 33x (285 µs to 9.44 ms).

What happened:
1. The prio-40 client sends and blocks.
2. The server should run, but it has **priority 10**. The prio-20 hog is ready, so the hog runs.
3. The client (the most important thread) now waits for the *least* important work in the system. This is **priority inversion**.
   The delay is bounded only by the hog's spin window, up to 9 ms.

## Step 4: Fix it with one flag (1 min)

```sh
/tmp/ping inherit hog       # any first argument other than "fixed" keeps the default channel
# inheriting channel, hog on: p50 153676 ns  p99 1019954 ns  max 70565989 ns   (measured)
```

With the default channel (`ChannelCreate(0)`), QNX applies **priority inheritance**. While the server handles the prio-40 client's
message, it runs at priority 40 and preempts the hog. The default is correct for control loops. `_NTO_CHF_FIXED_PRIORITY`
exists for servers that must *not* be boosted. Use it only if you understand this experiment.

All four runs side by side (QNX 8.0, QEMU TCG, 2000 round trips each; `docs/evidence/codelab-ping-qemu-tcg.txt`):

| command | channel | hog | p50 | p99 | max |
|---|---|---|---:|---:|---:|
| `ping` | inheriting | off | 161.7 µs | 0.77 ms | 2.74 ms |
| `ping fixed` | fixed priority | off | 285.3 µs | 3.99 ms | 35.96 ms |
| `ping inherit hog` | inheriting | on | 153.7 µs | 1.02 ms | 70.57 ms |
| `ping fixed hog` | fixed priority | on | **9.44 ms** | **95.30 ms** | 256.79 ms |

Read the **p50** column first: with 2000 samples it is the stable number. p99 rests on 20 samples and `max` on one, and under
emulation both also contain host scheduling noise (see the 70 ms `max` in the third row).

> Exact numbers depend on your host. QEMU adds noise from the host OS, so use hardware for real budgets.

## Step 5: Publish data with a resource manager (3 min)

In QNX, drivers and services are ordinary processes that **own a piece of the path space**. Open `codelab/code/pingdev.c`:

```c
dispatch_t *dpp = dispatch_create();
iofunc_func_init(_RESMGR_CONNECT_NFUNCS, &cfuncs, _RESMGR_IO_NFUNCS, &iofuncs);
iofuncs.read = io_read;                                  // our handler for read()
iofunc_attr_init(&attr, S_IFREG | 0444, NULL, NULL);
resmgr_attach(dpp, NULL, "/dev/ping", _FTYPE_ANY, 0, &cfuncs, &iofuncs, &attr);
for (;;) { ctp = dispatch_block(ctp); dispatch_handler(ctp); }
```

`io_read()` formats a line and replies with `MsgReply(ctp->rcvid, n, text + offset, n)`. A `read()` from *any* program is just
a message to this process. Try it:

```sh
/tmp/pingdev &
cat /dev/ping            # pong #1 at 123.456789012
cat /dev/ping            # pong #2 ...
ls -l /dev/ping
```

`cat` has no idea that `/dev/ping` is a user-space process. `qnx-pulse` uses the same mechanism for `/dev/pulse/stats`, `hist.json` and
a writable `ctl` file.

## Step 6: See it as histograms (2 min, optional)

This step uses the full repository (`target/` and `host/`), not only `codelab/code/`.

```sh
# host
make -C target && scp target/build/x86_64/qnx-pulse root@<target-ip>:/tmp/
# target
/tmp/qnx-pulse -S 5 &          # sweep: inherit/fixed x idle/load, 5 s each
cat /dev/pulse/stats
echo 'mode fixed; load on' > /dev/pulse/ctl
# host
cd host && python3 -m pulseviz web --source tcp:<target-ip>:7311
```

The **Tail (exceedance)** chart shows the probability that a round trip takes longer than *x*. Inheriting channels drop off within
microseconds. `fixed/load` stays near 100% out to milliseconds. To make it a regression test:

```sh
/tmp/qnx-pulse -q -S 10 -t 40 -o /tmp/run.json          # target
python3 -m pulseviz gate --source file:run.json --scenario inherit/load --p99 50us   # host, exit 1 if over budget
python3 -m pulseviz gate --source file:run.json --max-ratio inherit/load:inherit/idle --p50 2   # ratio: also valid in QEMU
```

`qnx-pulse -x` runs the same experiment with the servers in a **second process**, registered with `name_attach()` and found
with `name_open()`. The result is the same: inheritance follows the message across the process boundary.

No QNX target? `python3 -m pulseviz web --source sim` runs the same dashboard on a physics model of this experiment.

## Step 7: From diagnosis to self-healing (3 min, optional)

Two more tools in `host/` close the loop: one finds the inversion in a kernel trace, the other fixes it on a running target and
measures the effect.

**Find it in a kernel trace.** Record the fixed-priority scenario with the kernel's own event log, print it as text, and let
pulseviz look for episodes where the prio-40 client is blocked on the prio-10 server while the prio-20 hog holds the CPU:

```sh
# target (as root): 1 s of scheduler + IPC events while qnx-pulse runs 'mode fixed; load on'
tracelogger -w -F1 -F2 -s 1 -f /dev/shmem/fix.kev
traceprinter -p "%t CPU:%02C %Z:%z" -f /dev/shmem/fix.kev > /tmp/fix.txt
# host (copy fix.txt over, or use the committed trace of exactly this run)
cd host && python3 -m pulseviz inversions ../docs/evidence/trace-3-fixed-load.txt
python3 -m pulseviz gate --trace ../docs/evidence/trace-2-inherit-load.txt --max-inversions 0   # PASS: inheriting channel
```

The committed fixed-priority trace gives **2 episodes (215 µs and 5.64 ms)**, each naming the client (tid 5, prio 40), the server
stuck at prio 10 (tid 3) and the preempting hog (tid 4, prio 20), with the hint to remove `_NTO_CHF_FIXED_PRIORITY`. The two
inheriting traces give 0. The detector reads any `traceprinter` dump, so try it on a trace of your own system. Add `--json` for
scripts, or start the dashboard with `--trace <file>` to see the episodes on a per-thread timeline.

**Heal it live.** With the probe from Step 6 running on the target:

```sh
cd host && python3 -m pulseviz heal --source tcp:<target-ip>:7311 --inject --once --log heal.jsonl
```

`--inject` takes an inheriting baseline first, then switches the probe to `mode fixed` (the fault). The supervisor sees the
pattern, sends `sweep 0; mode inherit` through the probe's control path (the same as `echo 'mode inherit' > /dev/pulse/ctl`), and
prints a heal event with the median and p99 before and after and the source line to change. Measured on QNX 8.0 in QEMU TCG, three
runs: median 3.41 ms → 163.8 µs, 852 µs → 163.8 µs and 4.19 ms → 147.5 µs (`docs/evidence/heal-qnx-qemu-tcg.txt`). Compare the
ratio, not the absolute times. In the dashboard, `python3 -m pulseviz web --source tcp:<target-ip>:7311 --heal` shows a heal marker
and a before/after card. No target? `make heal-sim` runs the same flow on simulated data.

The live switch works because qnx-pulse owns both channels. In your own code the fix is the one from Step 4: drop the flag.

**Check your whole system (2 min, optional).** Leave out the pid filter and trace everything for a few seconds. On a 2-CPU
target, `traceprinter` prints one CPU buffer after the other; the detector handles that.

```sh
# target (as root): 5 s, every process; pidin in the middle gives program names
tracelogger -w -F1 -F2 -s 5 -f /dev/shmem/sys.kev & sleep 2; pidin -f anp > /tmp/sys.pidin; wait
traceprinter -p "%t CPU:%02C %Z:%z" -f /dev/shmem/sys.kev > /tmp/sys.txt
# host: one block per inversion pattern instead of one per episode
cd host && python3 -m pulseviz inversions sys.txt --summary --pidin sys.pidin
```

No target? The repository has two such traces from QNX 8.0 (`make systemwide`): a stock system (8,057 message exchanges between
QNX's own services, 0 inversions) and the same system with one fixed-priority channel (446 episodes, all one client/server
pair, preempted by the program's hog and by stock prio-21 threads such as `io-sock`).

## Step 8: Let the fix loop repair a bug for you (2 min, optional, no QNX needed)

Steps 3 and 4 fixed the inversion by hand. `pulseviz fix` does the same from the kernel trace: it proposes a patch, builds it
with `qcc`, reruns it under `tracelogger`, and keeps it only if the new trace shows zero inversions.

```sh
make fix-replay        # the four training bugs in codelab/bugs/, replaying recorded live QNX 8.0 runs
make fix-replay-heldout # the held-out bugs, replayed: each must reach its live verdict, pass or fail
make demo-web          # one page at http://127.0.0.1:8731: recorded run, kernel trace and the Fix card
make fix-live BUG=two_hop   # the same loop live on your QNX 8.0 target (about 95 s)
```

In `two_hop` the first patch removes all message-passing inversions and exposes a mutex without inheritance; the Fix card marks
that step **IMPROVED · gate FAIL**, and the second patch, planned from the new trace, reaches 0.

**A QNX detail worth knowing: a server can be boosted only after its first `MsgReceive()`.** QNX gives a server thread the
client's priority when it receives the message, and, if no thread is RECEIVE-blocked, boosts "one server thread that's
associated with the channel". A thread becomes associated with a channel when it calls `MsgReceive()` on it (QNX 8.0 System
Architecture, *Server boost*). So a request sent while the server thread is still starting up (created, maybe already at its
low run priority, but not yet in `MsgReceive()`) has nobody to boost: the server waits READY at its own priority behind any
mid-priority thread. It is a start-up race, so it does not show up in every run. See it in a recorded trace:

```sh
cd host && python3 -m pulseviz inversions ../docs/evidence/fix/heldout_chain/round5-no-candidate/trace-a90d25a77e34.txt
# ... start-up race: server pid 12759059 tid 2 had not yet called MsgReceive() when the priority-45 client sent ...
```

The detector knows the server had never been RECEIVE-blocked because the trace saw the thread being created (`THCREATE`) and
no `THRECEIVE` before the client blocked. The fix is ordering, not priorities: do not let clients send until every server
thread is RECEIVE-blocked. `pulseviz fix` inserts that wait after each `pthread_create()` whose thread reaches `MsgReceive()`
(or `dispatch_block()`), using the process manager's own view of the thread:

```c
procfs_status st = { .tid = tid };                         // fd = open("/proc/self/ctl", O_RDONLY)
devctl(fd, DCMD_PROC_TIDSTATUS, &st, sizeof st, NULL);     // st.state == STATE_RECEIVE: associated, safe to send
```

Creating the server thread at a higher priority (`pthread_attr_setinheritsched(&a, PTHREAD_EXPLICIT_SCHED)` and
`pthread_attr_setschedparam`) does **not** close the window if the thread lowers itself before its first `MsgReceive()`, and a
semaphore posted just before `MsgReceive()` still leaves a gap after the post. Waiting for the RECEIVE state has no gap.
`scripts/race_check.py` repeats the race on the target with and without that wait (results in
`docs/evidence/fix/heldout_chain/race-check/`).

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `qcc: command not found` | The SDP environment is not loaded. Run `source ~/qnx800/qnxsdp-env.sh` in this shell (macOS: prefix commands with `scripts/qnx-env.sh`). |
| `qcc` stops with a license error | Accept and deploy the QNX Everywhere license in the myQNX License Manager, then sign in again in QNX Software Center. |
| `/tmp/ping: cannot execute` or `Exec format error` on your PC | The binary is for QNX. Run it on the target, not on the host. |
| `fixed hog` is **not** slower than `inherit hog` | The threads are not sharing a CPU, so the hog runs elsewhere. Check that `ThreadCtl(_NTO_TCTL_RUNMASK, (void *)1)` is in `set_prio()` and that the call did not fail. |
| `scp` fails or `sshd` dies with a memory fault | Seen under QEMU TCG with `-cpu max`. Put the binaries into the image instead: add `[perms=555] bin/qnxping=/path/to/codelab/code/ping` (and `pingdev`) to `local/snippets/system_files.custom`, run `mkqnximage --build`, reboot, and run `qnxping` (it lands in `/system/bin`). |
| `cat /dev/ping`: `No such file or directory` | `pingdev` is not running, or it was started as a non-root user. `resmgr_attach()` needs root (or the `PROCMGR_AID_PATHSPACE` ability). |
| `cat /dev/ping` prints the same line forever | Your `io_read()` ignores the offset. Reply with 0 bytes once the offset is past the end of the text. |
| Numbers jump by 10x between runs | You are on an emulated target. Compare medians and ratios, repeat the run three times, and use hardware for absolute budgets. |
| `mkqnximage --run` cannot set up its network bridge | Use the user-mode networking launchers in `scripts/` (`run-qemu-docker.sh`), which need no bridge. |

## What you learned
- QNX IPC is synchronous and copy-based, and it is how every QNX service works.
- **Priority inheritance** through message passing protects high-priority clients from medium-priority load. One flag removes it.
- A **resource manager** turns your process into a filesystem object any tool can read or write.
- A kernel trace shows each inversion episode, and a supervisor can detect, mitigate and measure it while the system runs.

**Next:** run the experiment on a Raspberry Pi 4 (`make ARCH=aarch64le`), lower the clock period with `qnx-pulse -k 100000`, and
trace a run with `tracelogger` to see the priority boost event by event. `docs/evidence/trace-priority-inheritance.md` shows such a
trace of this experiment and how to capture your own.
