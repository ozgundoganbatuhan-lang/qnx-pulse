# prio_drop_server: deliberate training bug

Written on purpose by the qnx-pulse authors as a test subject for `pulseviz fix` (the training program of the catalog rule
`server-keep-inherited-priority`); not taken from any product. Normal channel, so the kernel runs the server at the
client's priority 40; the server then calls `pthread_setschedprio(pthread_self(), 10)` before replying and a prio-20 hog
runs in between. The trace shows each wait as `dropped`: the server reached 40, then ran at 10 before `MsgReply`.
The recorded live run on QNX 8.0 (QEMU TCG) is in [docs/evidence/fix/prio_drop_server](../../../docs/evidence/fix/prio_drop_server).

```sh
qcc -Vgcc_ntox86_64 -O2 -Wall -o prio_drop_server main.c && ./prio_drop_server 1.5     # on the target: prints one RESULT line
```
