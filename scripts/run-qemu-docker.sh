#!/usr/bin/env bash
# Run a QNX 8.0 x86_64 QEMU image inside the Ubuntu container with TCG
# (software CPU emulation: colima has no nested KVM, and Homebrew no longer
# ships qemu bottles for Intel Macs). Real QNX 8.0, but slow and noisy.
#
#   IMG_DIR=vm/img scripts/run-qemu-docker.sh            # detached
#   python3 scripts/qnx-console.py 'uname -a'             # talk to the serial console
#
# Ports on the Mac: 127.0.0.1:4444 serial console (also logged to
# $IMG_DIR/serial.log), 127.0.0.1:7311 qnx-pulse TCP stream, 127.0.0.1:2222 ssh.
# Note: under TCG with -cpu max, OpenSSH's sshd crashes on this image
# (memory fault), and -cpu qemu64 does not boot QNX, so the workflow uses the
# serial console + the probe's own TCP stream, with the binaries built into the
# image (vm/img/local/snippets/system_files.custom).
set -euo pipefail
IMG_DIR="$(cd "${IMG_DIR:-vm/img}" && pwd)"
SMP="${SMP:-2}"; MEM="${MEM:-1G}"
if [ -z "${DOCKER_HOST:-}" ] && [ -S "$HOME/.colima/default/docker.sock" ]; then
  export DOCKER_HOST="unix://$HOME/.colima/default/docker.sock"
fi
for f in output/ifs.bin output/disk-qemu.vmdk; do
  [ -f "$IMG_DIR/$f" ] || { echo "missing $IMG_DIR/$f"; exit 1; }
done
docker rm -f qnx-target >/dev/null 2>&1 || true
rm -f "$IMG_DIR/serial.log"
docker run -d --platform linux/amd64 --name qnx-target \
  -p 127.0.0.1:2222:2222 -p 127.0.0.1:7311:7311 -p 127.0.0.1:4444:4444 \
  -v "$IMG_DIR:/img" -w /img qnx-pulse-host:24.04 \
  qemu-system-x86_64 -accel tcg,thread=multi -cpu max -smp "$SMP" -m "$MEM" \
    -kernel output/ifs.bin \
    -drive file=output/disk-qemu.vmdk,if=ide,id=drv0,snapshot=on \
    -netdev user,id=net0,hostfwd=tcp:0.0.0.0:2222-:22,hostfwd=tcp:0.0.0.0:7311-:7311 \
    -device virtio-net-pci,netdev=net0,mac=52:54:00:d4:17:ae \
    -object rng-random,filename=/dev/urandom,id=rng0 -device virtio-rng-pci,rng=rng0 \
    -chardev socket,id=s0,host=0.0.0.0,port=4444,server=on,wait=off,logfile=/img/serial.log \
    -serial chardev:s0 -display none -vga none >/dev/null
echo "booting QNX 8.0 (TCG)... waiting for 'Startup complete'"
for i in $(seq 1 60); do
  sleep 5
  grep -aq "Startup complete" "$IMG_DIR/serial.log" 2>/dev/null && { echo "target up"; exit 0; }
done
echo "timeout; see $IMG_DIR/serial.log"; exit 1
