# Kernel trace: priority inheritance on `MsgSend()`, event by event

The latency histograms show *that* the inheriting channel is faster under load. This trace shows *why*, using QNX's own
instrumented kernel. Nothing here comes from qnx-pulse's measurements: every line is a kernel event printed by `traceprinter`.

- Target: QNX 8.0.0 x86_64, kernel `procnto-smp-instr`, in QEMU 8.2 with TCG (software emulation), 2 vCPUs, 2026-12-04.
- Tools: `tracelogger` (part of the default `mkqnximage` image) and `traceprinter` (added to the image, see `docs/SETUP.md`).
- Threads of `qnx-pulse`, all pinned to CPU 0: **tid 2** = server on the inheriting channel (base priority 10),
  **tid 3** = server on the `_NTO_CHF_FIXED_PRIORITY` channel (priority 10), **tid 4** = CPU hog (priority 20),
  **tid 5** = client (priority 40).
- Time format: `seconds.milliseconds.microseconds`. Absolute times are emulation times; look at the order of events and the
  `priority:` field.

The full excerpts are in `trace-1-first-boost.txt`, `trace-2-inherit-load.txt` and `trace-3-fixed-load.txt` (unedited
`traceprinter` lines, filtered with `grep` to the qnx-pulse process).

## 1. The boost itself: the server goes from priority 10 to 40

Captured across the start of `qnx-pulse -m inherit -l`. Before the first message, the server waits in `MsgReceive()` at its own
priority 10. The client (priority 40) sends, and the very next scheduling event is the server **running at priority 40**:

```
1.206.682us CPU:00 THREAD:THRECEIVE pid:3526671 tid:2 priority:10 policy:1     <- server blocked in MsgReceive at prio 10
...
1.344.001us CPU:00 THREAD:THRUNNING pid:3526671 tid:5 priority:40 policy:1     <- client wakes up
1.346.020us CPU:00 COMM:SND_MESSAGE rcvid:0x00040001 pid:3526671                <- client calls MsgSend
1.346.206us CPU:00 THREAD:THREPLY pid:3526671 tid:5 priority:40 policy:1       <- client is REPLY-blocked
1.346.219us CPU:00 THREAD:THRUNNING pid:3526671 tid:2 priority:40 policy:1     <- server runs at prio 40: inherited
1.346.241us CPU:00 COMM:REC_MESSAGE rcvid:0x00040001 pid:3526671
1.346.433us CPU:00 COMM:REPLY_MESSAGE tid:5 pid:3526671                         <- MsgReply
1.346.446us CPU:00 THREAD:THREADY pid:3526671 tid:5 priority:40 policy:1
1.346.529us CPU:00 THREAD:THRECEIVE pid:3526671 tid:2 priority:40 policy:1     <- server waits again, still listed at 40
```

The server keeps the inherited priority while it waits for the next message, which is also what `pidin` shows
(`40f RECEIVE` in `pidin-qnx-pulse.txt`).

## 2. Inheriting channel under load: the hog cannot get in between

The prio-20 hog (tid 4) is ready to run the whole time. The server still runs immediately after the send, because at priority 40
it outranks the hog. The hog only gets the CPU after the server is back in `MsgReceive()`:

```
0.181.154us CPU:00 THREAD:THREADY pid:1171458 tid:4 priority:20 policy:1       <- hog is ready
0.181.268us CPU:00 THREAD:THRUNNING pid:1171458 tid:5 priority:40 policy:1
0.181.425us CPU:00 COMM:SND_MESSAGE rcvid:0x00040001 pid:1171458                <- MsgSend
0.181.480us CPU:00 THREAD:THREPLY pid:1171458 tid:5 priority:40 policy:1
0.181.491us CPU:00 THREAD:THRUNNING pid:1171458 tid:2 priority:40 policy:1     <- server at 40 runs before the hog
0.181.515us CPU:00 COMM:REC_MESSAGE rcvid:0x00040001 pid:1171458
0.181.563us CPU:00 COMM:REPLY_MESSAGE tid:5 pid:1171458                         <- reply 138 us after the send
...
0.182.154us CPU:00 THREAD:THRECEIVE pid:1171458 tid:2 priority:40 policy:1
0.182.161us CPU:00 THREAD:THRUNNING pid:1171458 tid:4 priority:20 policy:1     <- only now the hog runs
```

## 3. Fixed-priority channel under load: priority inversion

Same process, after `echo 'mode fixed' > /dev/pulse/ctl`. The client now sends to the `_NTO_CHF_FIXED_PRIORITY` channel.
The server (tid 3) becomes ready but **stays at priority 10**, so the scheduler picks the prio-20 hog instead. The prio-40 client
stays REPLY-blocked for 5.6 ms while the hog spins:

```
0.144.877us CPU:00 THREAD:THRUNNING pid:1171458 tid:5 priority:40 policy:1
0.144.980us CPU:00 COMM:SND_MESSAGE rcvid:0x00040002 pid:1171458                <- MsgSend
0.145.002us CPU:00 THREAD:THREADY pid:1171458 tid:3 priority:10 policy:1       <- server ready, but still prio 10
0.145.037us CPU:00 THREAD:THREPLY pid:1171458 tid:5 priority:40 policy:1       <- client blocked
0.145.051us CPU:00 THREAD:THRUNNING pid:1171458 tid:4 priority:20 policy:1     <- the hog runs instead of the server
0.150.688us CPU:00 THREAD:THNANOSLEEP pid:1171458 tid:4 priority:20 policy:1   <- hog finally sleeps, 5.6 ms later
0.150.702us CPU:00 THREAD:THRUNNING pid:1171458 tid:3 priority:10 policy:1     <- server runs at prio 10
0.150.733us CPU:00 COMM:REC_MESSAGE rcvid:0x00040002 pid:1171458
0.150.792us CPU:00 COMM:REPLY_MESSAGE tid:5 pid:1171458                         <- reply 5.81 ms after the send
```

## What the trace adds to the histograms

| | inheriting channel | `_NTO_CHF_FIXED_PRIORITY` |
|---|---|---|
| server priority while serving | **40** (the client's) | **10** (its own) |
| who runs right after `MsgSend` | the server | the prio-20 hog |
| send-to-reply times seen in the excerpts | 79 to 876 µs, median 138 µs (9 exchanges) | 0.55, 4.19, 5.81, 10.50 ms (4 exchanges) |

The send-to-reply times are computed from the `SND_MESSAGE` and `REPLY_MESSAGE` timestamps in the excerpt files. They are a few
exchanges, not a statistic; the statistics are in `docs/runs/`. The one fast fixed-priority exchange (0.55 ms) happened while the
hog was in the sleeping part of its duty cycle.

## Reproduce

On the target (root). `-F1 -F2` drops kernel-call and interrupt events so the file stays small; `-w` records wide events.

```sh
qnx-pulse -q -r 20 -l -m inherit -p 0 &
tracelogger -w -F1 -F2 -s 1 -f /dev/shmem/inh.kev
echo 'mode fixed' > /dev/pulse/ctl; sleep 2
tracelogger -w -F1 -F2 -s 1 -f /dev/shmem/fix.kev
echo quit > /dev/pulse/ctl
traceprinter -p "%t CPU:%02C %Z:%z" -f /dev/shmem/inh.kev | grep <pid of qnx-pulse>
traceprinter -p "%t CPU:%02C %Z:%z" -f /dev/shmem/fix.kev | grep <pid of qnx-pulse>
```

For trace 1, start `tracelogger -w -F1 -F2 -s 3 -f /dev/shmem/boot.kev &` first and `qnx-pulse` one second later.
The `.kev` files can also be opened in the System Profiler of QNX Momentics for a timeline view.
