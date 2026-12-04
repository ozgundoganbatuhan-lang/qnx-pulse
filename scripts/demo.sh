#!/usr/bin/env bash
# One-shot demo against a running QEMU target (see run-qemu-macos.sh):
# copies the binary, starts the probe with a sweep, opens the dashboard.
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
TARGET="${TARGET:-root@127.0.0.1}"; PORT="${SSH_PORT:-2222}"
BIN="$REPO/target/build/x86_64/qnx-pulse"
[ -f "$BIN" ] || { echo "build first: scripts/qnx-env.sh make -C target"; exit 1; }
scp -P "$PORT" "$BIN" "$TARGET:/tmp/qnx-pulse"
ssh -p "$PORT" "$TARGET" 'slay -f qnx-pulse 2>/dev/null; nohup /tmp/qnx-pulse -q -S 5 >/tmp/qnx-pulse.log 2>&1 &'
sleep 1
cd "$REPO/host" && exec python3 -m pulseviz web --source tcp:127.0.0.1:7311 --record "$REPO/docs/runs/run-$(date +%Y%m%d-%H%M%S).jsonl"
