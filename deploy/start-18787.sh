#!/usr/bin/env bash
# Foundry Guard v6.0 Side-by-Side Branch Preview Launcher (Port 18787)
# Runs in complete isolation from production :8787 (separate SQLite DB, Vault, and Service Unit).
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
HOST="${1:-0.0.0.0}"
PORT="${2:-18787}"

# Ensure co-located Docker bridge (LiteLLM :4000 / NewAPI :3000) can reach host.docker.internal:${PORT} when UFW is active
if command -v ufw >/dev/null 2>&1; then
  if [[ "$(id -u)" -eq 0 ]] && ufw status 2>/dev/null | grep -q "Status: active"; then
    ufw allow in on docker0 to any port "$PORT" proto tcp >/dev/null 2>&1 || true
    ufw allow from 172.16.0.0/12 to any port "$PORT" proto tcp >/dev/null 2>&1 || true
  elif sudo -n true >/dev/null 2>&1 && sudo -n ufw status 2>/dev/null | grep -q "Status: active"; then
    sudo -n ufw allow in on docker0 to any port "$PORT" proto tcp >/dev/null 2>&1 || true
    sudo -n ufw allow from 172.16.0.0/12 to any port "$PORT" proto tcp >/dev/null 2>&1 || true
  fi
fi

chmod +x "${REPO_DIR}/service-ctl.sh"
"${REPO_DIR}/service-ctl.sh" start --host "$HOST" --port "$PORT" --force

DATA_SUFFIX=""
[[ "$PORT" != "8787" ]] && DATA_SUFFIX="-${PORT}"

echo "================================================================================"
echo " Foundry Guard v6.1.1 Branch Sandbox Running on Port ${PORT}!"
echo " - Local Browser : http://127.0.0.1:${PORT}"
echo " - Employee /me  : http://127.0.0.1:${PORT}/?portal=me"
echo " - Isolated Data : ${REPO_DIR}/.foundry-guard-data${DATA_SUFFIX}/foundry-guard.env"
echo " - Production :8787 remains 100% untouched!"
echo "================================================================================"
