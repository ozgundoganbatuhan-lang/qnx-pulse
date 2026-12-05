# mutex_no_inherit: deliberate training bug

Written on purpose by the qnx-pulse authors as a test subject for `pulseviz fix`; not taken from any product.
See [../README.md](../README.md) for what the bug is, what the kernel trace shows and which catalog fix applies.
The recorded live run on QNX 8.0 (QEMU TCG) is in [docs/evidence/fix/mutex_no_inherit](../../../docs/evidence/fix/mutex_no_inherit).

```sh
qcc -Vgcc_ntox86_64 -O2 -Wall -o mutex_no_inherit main.c && ./mutex_no_inherit 1.5     # on the target: prints one RESULT line
```
