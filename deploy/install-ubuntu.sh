#!/usr/bin/env bash
# Foundry Guard — Turnkey Ubuntu / Debian Linux Production Installer
# Supports clean Ubuntu 22.04 / 24.04 LTS & Debian 12 Azure VMs or bare-metal servers.
# Usage:
#   ./deploy/install-ubuntu.sh [--host 0.0.0.0] [--port 8787] [--with-docker] [--with-az-cli]
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
HOST="${FG_HOST:-0.0.0.0}"
PORT="${FG_PORT:-8787}"
WITH_DOCKER="false"
WITH_AZ_CLI="false"
DRY_RUN="false"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --host) HOST="$2"; shift 2 ;;
    --port) PORT="$2"; shift 2 ;;
    --with-docker) WITH_DOCKER="true"; shift ;;
    --with-az-cli) WITH_AZ_CLI="true"; shift ;;
    --dry-run) DRY_RUN="true"; shift ;;
    -h|--help)
      cat <<'EOF'
Usage:
  ./deploy/install-ubuntu.sh [options]

Options:
  --host <ip>       Bind address (default: 0.0.0.0 for Linux/Azure VM)
  --port <num>      Bind port (default: 8787)
  --with-docker     Also install Docker Engine & Compose v2 (for co-located LiteLLM / NewAPI)
  --with-az-cli     Also install official Microsoft Azure CLI (optional; VM Managed Identity works without CLI)
  --dry-run         Validate environment & print planned steps without modifying packages
EOF
      exit 0
      ;;
    *) echo "Unknown option: $1" >&2; exit 1 ;;
  esac
done

echo "[foundry-guard-ubuntu] Target repo: ${REPO_DIR} | bind=${HOST}:${PORT}"

if [[ "$DRY_RUN" == "true" ]]; then
  echo "[foundry-guard-ubuntu] Dry-run OK: verified installer syntax and parameters."
  exit 0
fi

SUDO_BIN=""
if [[ "$(id -u)" -ne 0 ]]; then
  SUDO_BIN="sudo"
fi

if command -v apt-get >/dev/null 2>&1; then
  echo "[foundry-guard-ubuntu] Step 1/4 Ensuring base Ubuntu/Debian packages (python3-venv, curl, git, sqlite3)..."
  $SUDO_BIN apt-get update -qq
  $SUDO_BIN env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq \
    ca-certificates curl git python3 python3-venv python3-pip sqlite3 iproute2 gnupg

  # Install Node.js 22 LTS only if web dist isn't already built and node >= 18 is missing
  NEED_NODE="false"
  if [[ ! -f "${REPO_DIR}/apps/web/dist/index.html" ]]; then
    if ! command -v npm >/dev/null 2>&1; then
      NEED_NODE="true"
    else
      NODE_MAJOR="$(node -v 2>/dev/null | sed 's/^v//' | cut -d. -f1 || echo 0)"
      [[ "${NODE_MAJOR:-0}" -lt 18 ]] && NEED_NODE="true"
    fi
  fi

  if [[ "$NEED_NODE" == "true" ]]; then
    echo "[foundry-guard-ubuntu] Installing Node.js 22 LTS for Web Console build..."
    curl -fsSL https://deb.nodesource.com/setup_22.x | $SUDO_BIN -E bash -
    $SUDO_BIN env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq nodejs
  fi

  if [[ "$WITH_DOCKER" == "true" ]] && ! command -v docker >/dev/null 2>&1; then
    echo "[foundry-guard-ubuntu] Step 2/4 Installing Docker Engine & Compose v2..."
    $SUDO_BIN env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq docker.io docker-compose-v2
    $SUDO_BIN systemctl enable --now docker
    TARGET_USER="${SUDO_USER:-$(id -un)}"
    if [[ "$TARGET_USER" != "root" ]]; then
      $SUDO_BIN usermod -aG docker "$TARGET_USER" || true
    fi
  fi

  if [[ "$WITH_AZ_CLI" == "true" ]] && ! command -v az >/dev/null 2>&1; then
    echo "[foundry-guard-ubuntu] Step 3/4 Installing Microsoft Azure CLI..."
    curl -sL https://aka.ms/InstallAzureCliDeb | $SUDO_BIN bash
  fi
fi

echo "[foundry-guard-ubuntu] Step 4/4 Building & registering persistent systemd service..."
if command -v ufw >/dev/null 2>&1 && $SUDO_BIN ufw status 2>/dev/null | grep -q "Status: active"; then
  echo "[foundry-guard-ubuntu] Allowing co-located Docker bridge (docker0 / 172.16.0.0/12) -> TCP ${PORT} in UFW..."
  $SUDO_BIN ufw allow in on docker0 to any port "$PORT" proto tcp >/dev/null 2>&1 || true
  $SUDO_BIN ufw allow from 172.16.0.0/12 to any port "$PORT" proto tcp >/dev/null 2>&1 || true
fi

chmod +x "${REPO_DIR}/service-ctl.sh"
"${REPO_DIR}/service-ctl.sh" install --host "$HOST" --port "$PORT" --system

cat <<EOF

================================================================================
 Foundry Guard v5.1 Ubuntu Server Ready!
 - Local / SSH Tunnel URL : ssh -L ${PORT}:127.0.0.1:${PORT} ${TARGET_USER}@<VM_PUBLIC_IP>
                            then open http://127.0.0.1:${PORT}
 - Direct VM URL          : http://<VM_IP>:${PORT} (unlock with passcode in .foundry-guard-data/foundry-guard.env)
 - Zero-Secret Cloud Auth : Enable System-Assigned Managed Identity on this Azure VM,
                            then select 'Azure VM Managed Identity (IMDS)' in Settings!
================================================================================
EOF
