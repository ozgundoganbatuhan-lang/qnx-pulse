#!/usr/bin/env bash
# Boot a QNX 8.0 x86_64 QEMU image on macOS with a native QEMU (Intel: HVF).
# NOTE: untested alternative. The published results used run-qemu-docker.sh (TCG).
#
#   IMG_DIR=~/qnx800/images/qemu/qemu scripts/run-qemu-macos.sh
#
# IMG_DIR must contain output/ifs.bin and output/disk-qemu.vmdk, i.e. either
#   - the QNX Everywhere "QEMU quickstart" image (QSC package
#     com.qnx.qnx800.quickstart.qemu, unpacked with unpack_qemu_image.sh), or
#   - an image built with `mkqnximage --type=qemu --arch=x86_64 --build`.
#
# User-mode networking with port forwards replaces the virbr0 bridge used by
# `mkqnximage --run` on Linux:
#   localhost:2222 -> target ssh (22)    localhost:7311 -> qnx-pulse stream
# Serial console is this terminal (Ctrl-A x quits QEMU).
set -euo pipefail
IMG_DIR="${IMG_DIR:-$HOME/qnx800/images/qemu/qemu}"
SMP="${SMP:-4}"; MEM="${MEM:-4G}"
ACCEL="${ACCEL:-hvf}"            # use ACCEL=tcg if HVF is unavailable
GRAPHICS="${GRAPHICS:-0}"        # 1 = open a window (QNX Developer Desktop)

command -v qemu-system-x86_64 >/dev/null || { echo "brew install qemu"; exit 1; }
for f in output/ifs.bin output/disk-qemu.vmdk; do
  [ -f "$IMG_DIR/$f" ] || { echo "missing $IMG_DIR/$f"; exit 1; }
done
CPU=(-cpu host); [ "$ACCEL" = tcg ] && CPU=(-cpu max)
DISPLAY_ARGS=(-nographic -vga none)
[ "$GRAPHICS" = 1 ] && DISPLAY_ARGS=(-device virtio-vga -display cocoa)

cd "$IMG_DIR"
exec qemu-system-x86_64 -accel "$ACCEL" "${CPU[@]}" -smp "$SMP" -m "$MEM" \
  -kernel output/ifs.bin \
  -drive file=output/disk-qemu.vmdk,if=ide,id=drv0 \
  -netdev user,id=net0,hostfwd=tcp:127.0.0.1:2222-:22,hostfwd=tcp:127.0.0.1:7311-:7311 \
  -device virtio-net-pci,netdev=net0 \
  -serial mon:stdio "${DISPLAY_ARGS[@]}" \
  -pidfile output/qemu.pid
