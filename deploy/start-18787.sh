#!/usr/bin/env bash
# Foundry Guard v6.0 Side-by-Side Branch Preview Launcher (Port 18787)
# Runs in complete isolation from production :8787 (separate SQLite DB, Vault, and Service Unit).
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
HOST="${1:-0.0.0.0}"
PORT="${2:-18787}"

chmod +x "${REPO_DIR}/service-ctl.sh"
"${REPO_DIR}/service-ctl.sh" start --host "$HOST" --port "$PORT" --force

DATA_SUFFIX=""
[[ "$PORT" != "8787" ]] && DATA_SUFFIX="-${PORT}"

echo "================================================================================"
echo " Foundry Guard v6.0 Branch Sandbox Running on Port ${PORT}!"
echo " - Local Browser : http://127.0.0.1:${PORT}"
echo " - Employee /me  : http://127.0.0.1:${PORT}/?portal=me"
echo " - Isolated Data : ${REPO_DIR}/.foundry-guard-data${DATA_SUFFIX}/foundry-guard.env"
echo " - Production :8787 remains 100% untouched!"
echo "================================================================================"
