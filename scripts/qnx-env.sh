#!/usr/bin/env bash
# Run a command inside the Ubuntu 24.04 amd64 container with the QNX SDP 8.0
# environment sourced. Examples:
#   scripts/qnx-env.sh make -C target                # build target/build/x86_64/qnx-pulse
#   scripts/qnx-env.sh qcc --version
#   scripts/qnx-env.sh bash                          # interactive shell
# Env: QNX_SDP (default ~/qnx800), QNX_LIC (default ~/.qnx)
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
QNX_SDP="${QNX_SDP:-$HOME/qnx800}"
QNX_LIC="${QNX_LIC:-$HOME/.qnx}"
IMAGE=qnx-pulse-host:24.04

# colima's socket is not the default docker context; point at it if present
if [ -z "${DOCKER_HOST:-}" ] && [ -S "$HOME/.colima/default/docker.sock" ]; then
  export DOCKER_HOST="unix://$HOME/.colima/default/docker.sock"
fi
command -v docker >/dev/null || { echo "docker CLI missing (brew install docker colima)"; exit 1; }
if ! docker info >/dev/null 2>&1; then
  echo "starting colima (Linux x86_64 VM for Docker)..."
  colima start --cpu 4 --memory 6 --disk 60
fi
docker image inspect "$IMAGE" >/dev/null 2>&1 || \
  docker build --platform linux/amd64 -t "$IMAGE" -f "$REPO/scripts/Dockerfile.qnx-host" "$REPO/scripts"

[ -f "$QNX_SDP/qnxsdp-env.sh" ] || {
  echo "QNX SDP 8.0 not found at $QNX_SDP (expected qnxsdp-env.sh)."
  echo "Install it first: see docs/SETUP.md, step 2."; exit 1; }

TTY=(); [ -t 0 ] && TTY=(-it)
# The SDP is mounted at the SAME absolute path as on the Mac so absolute
# paths written by the installer keep working; HOME is /root inside.
exec docker run --rm ${TTY[@]+"${TTY[@]}"} --platform linux/amd64 \
  -v "$QNX_SDP:$QNX_SDP" -v "$QNX_LIC:/root/.qnx" -v "$REPO:/work" -w /work \
  "$IMAGE" bash -lc "source '$QNX_SDP/qnxsdp-env.sh' >/dev/null && $(printf '%q ' "$@")"
