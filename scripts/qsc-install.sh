#!/usr/bin/env bash
# Install QNX SDP 8.0 (+ the QEMU quickstart image) into ~/qnx800 from an Intel
# Mac, using the QNX Software Center *command-line* client inside the Ubuntu
# 24.04 amd64 container. Run it YOURSELF in a terminal:
#
#     scripts/qsc-install.sh
#
# It prompts for your myQNX e-mail and password (hidden input). Nothing is
# written to disk or shell history. The password is passed to
# qnxsoftwarecenter_clt as an argument inside the throwaway container,
# because that is the only way the CLT accepts it.
#
# Prereq: the QSC installer extracted to ~/qnx-installer/stage
#   (sh qnx-setup-*-linux.run --noexec --target ~/qnx-installer/stage)
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
STAGE="${STAGE:-$HOME/qnx-installer/stage}"
DEST="${QNX_SDP:-$HOME/qnx800}"
IMAGE=qnx-pulse-host:24.04
BASELINE="${BASELINE:-com.qnx.qnx800}"
EXTRA_PKGS="${EXTRA_PKGS:-com.qnx.qnx800.quickstart.qemu}"

if [ -z "${DOCKER_HOST:-}" ] && [ -S "$HOME/.colima/default/docker.sock" ]; then
  export DOCKER_HOST="unix://$HOME/.colima/default/docker.sock"
fi
[ -x "$STAGE/qnxsoftwarecenter/qnxsoftwarecenter_clt" ] || { echo "missing $STAGE (see header)"; exit 1; }
docker image inspect "$IMAGE" >/dev/null 2>&1 || \
  docker build --platform linux/amd64 -t "$IMAGE" -f "$REPO/scripts/Dockerfile.qnx-host" "$REPO/scripts"
mkdir -p "$DEST" "$HOME/.qnx"

read -r -p "myQNX e-mail: " QUSER
read -r -s -p "myQNX password (hidden): " QPASS; echo
export QUSER QPASS

run_clt() {
  docker run --rm -i --platform linux/amd64 -e QUSER -e QPASS \
    -v "$STAGE:/qsc:ro" -v "$HOME/.qnx:/root/.qnx" -v "$DEST:$DEST" \
    "$IMAGE" bash -c 'cd /qsc/qnxsoftwarecenter && ./qnxsoftwarecenter_clt -myqnx.user "$QUSER" -myqnx.password "$QPASS" "$@"' _ "$@"
}

echo "== 1/4 sync license keys from your myQNX account"
run_clt -syncLicenseKeys
run_clt -listLicenseKeys || true
echo "-- activate license keys that need remote activation"
run_clt -activateAll || true
KEYS="${QNX_LICENSE_KEY:-} $(run_clt -listLicenseKeys 2>&1 | grep -oE '[A-Z0-9]{4}(-[A-Z0-9]{4}){4}' | sort -u || true)"
for K in $KEYS; do echo "-- add/activate license key ${K:0:4}-****"; run_clt -addLicenseKey "$K" || true; done
LICKEY="$(echo $KEYS | tr " " "\n" | grep -E . | head -1)"
echo "== 2/4 mirror remote metadata (needed before install; can take several minutes)"
run_clt -mirror || true
echo "-- SDP 8.0 baselines visible to your account:"
run_clt -listQuery qnx800 2>/dev/null | grep -iE "com\.qnx\.qnx800" | head -20 || true
if [ "$BASELINE" = "com.qnx.qnx800" ]; then
  FOUND="$(run_clt -listQuery qnx800 2>/dev/null | grep -oE 'com\.qnx\.qnx800/[0-9][0-9A-Za-z._-]*' | sort -V | tail -1 || true)"
  [ -n "$FOUND" ] && BASELINE="$FOUND"
fi
echo "== 3/4 install baseline $BASELINE into $DEST (several GB, takes a while)"
run_clt -mirrorBaseline "$BASELINE" || true
if [ -n "${LICKEY:-}" ]; then run_clt -installBaseline "$BASELINE" -destination "$DEST" -deployLicense "$LICKEY"; else run_clt -installBaseline "$BASELINE" -destination "$DEST"; fi
echo "== 4/4 install extra packages: $EXTRA_PKGS"
run_clt -destination "$DEST" -installPackage "$EXTRA_PKGS" || \
  echo "(extra package install failed; check the id with: -listQuery qemu)"
unset QPASS
echo "done. verify: scripts/qnx-env.sh qcc -V"
