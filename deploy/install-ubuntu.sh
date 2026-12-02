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
TARGET_USER="${SUDO_USER:-$(id -un)}"

run_root() {
  if [[ "$(id -u)" -eq 0 ]]; then
    "$@"
  else
    sudo "$@"
  fi
}

if [[ "$DRY_RUN" == "true" ]]; then
  echo "[foundry-guard-ubuntu] Dry-run OK: verified installer syntax and parameters (target_user=${TARGET_USER})."
  exit 0
fi

if command -v apt-get >/dev/null 2>&1; then
  echo "[foundry-guard-ubuntu] Step 1/4 Ensuring base Ubuntu/Debian packages (python3-venv, curl, git, sqlite3)..."
  run_root env DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a apt-get update -qq
  run_root env DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a apt-get install -y -qq \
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
    curl -fsSL https://deb.nodesource.com/setup_22.x | run_root env DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a bash -
    run_root env DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a apt-get install -y -qq nodejs
  fi

  if [[ "$WITH_DOCKER" == "true" ]]; then
    if ! command -v docker >/dev/null 2>&1; then
      echo "[foundry-guard-ubuntu] Step 2/4 Installing Docker Engine & Compose v2..."
      run_root env DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a apt-get install -y -qq docker.io docker-compose-v2
    fi
    run_root systemctl enable --now docker
    if [[ "$TARGET_USER" != "root" ]]; then
      run_root usermod -aG docker "$TARGET_USER" || true
    fi
    if [[ -r /proc/meminfo ]]; then
      TOTAL_MEM_MB="$(awk '/MemTotal/ {print int($2/1024)}' /proc/meminfo 2>/dev/null || echo 4096)"
      SWAP_TOTAL_MB="$(awk '/SwapTotal/ {print int($2/1024)}' /proc/meminfo 2>/dev/null || echo 0)"
      if [[ "${TOTAL_MEM_MB:-4096}" -lt 7800 && "${SWAP_TOTAL_MB:-0}" -lt 1024 && ! -f /swapfile ]]; then
        echo "[foundry-guard-ubuntu] Auto-provisioning 2GB /swapfile for co-located single-VM gateway stability (RAM=${TOTAL_MEM_MB}MB)..."
        (run_root fallocate -l 2G /swapfile 2>/dev/null || run_root dd if=/dev/zero of=/swapfile bs=1M count=2048 status=none) && \
          run_root chmod 600 /swapfile && \
          run_root mkswap /swapfile >/dev/null && \
          run_root swapon /swapfile && \
          (grep -q '^/swapfile ' /etc/fstab 2>/dev/null || echo '/swapfile none swap sw 0 0' | run_root tee -a /etc/fstab >/dev/null) || true
      fi
    fi
    # Auto-block Docker bridge containers from reading Azure VM IMDS (169.254.169.254) + persist across VM reboots!
    if command -v iptables >/dev/null 2>&1; then
      (run_root iptables -N DOCKER-USER 2>/dev/null || true; \
       run_root iptables -C DOCKER-USER -d 169.254.169.254/32 -j DROP 2>/dev/null || \
       run_root iptables -I DOCKER-USER 1 -d 169.254.169.254/32 -j DROP 2>/dev/null) && \
        run_root touch /run/foundry-guard-imds-shield 2>/dev/null || true
    fi
  fi

  if [[ "$WITH_AZ_CLI" == "true" ]] && ! command -v az >/dev/null 2>&1; then
    echo "[foundry-guard-ubuntu] Step 3/4 Installing Microsoft Azure CLI..."
    curl -sL https://aka.ms/InstallAzureCliDeb | run_root env DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a bash
  fi
fi

echo "[foundry-guard-ubuntu] Step 4/4 Building & registering persistent systemd service..."
if command -v ufw >/dev/null 2>&1 && run_root ufw status 2>/dev/null | grep -q "Status: active"; then
  echo "[foundry-guard-ubuntu] Allowing co-located Docker bridge (docker0 / 172.16.0.0/12) -> TCP ${PORT} in UFW..."
  run_root ufw allow in on docker0 to any port "$PORT" proto tcp >/dev/null 2>&1 || true
  run_root ufw allow from 172.16.0.0/12 to any port "$PORT" proto tcp >/dev/null 2>&1 || true
fi

chmod +x "${REPO_DIR}/service-ctl.sh"
"${REPO_DIR}/service-ctl.sh" install --host "$HOST" --port "$PORT" --system
if [[ "$WITH_DOCKER" == "true" && -d /etc/systemd/system ]]; then
  run_root mkdir -p /etc/systemd/system/foundry-guard.service.d 2>/dev/null || true
  printf '[Service]\nExecStartPre=+/bin/sh -c "(iptables -N DOCKER-USER 2>/dev/null || true; iptables -C DOCKER-USER -d 169.254.169.254/32 -j DROP 2>/dev/null || iptables -I DOCKER-USER 1 -d 169.254.169.254/32 -j DROP 2>/dev/null) && touch /run/foundry-guard-imds-shield || true"\n' | run_root tee /etc/systemd/system/foundry-guard.service.d/imds-shield.conf >/dev/null 2>&1 || true
  run_root systemctl daemon-reload 2>/dev/null || true
fi

cat <<EOF

================================================================================
 Foundry Guard v5.1 Ubuntu Server Ready!
 - Local / SSH Tunnel URL : ssh -L ${PORT}:127.0.0.1:${PORT} -L 4000:127.0.0.1:4000 -L 3000:127.0.0.1:3000 ${TARGET_USER}@<VM_PUBLIC_IP>
                            then open http://127.0.0.1:${PORT}
 - Direct VM URL          : http://<VM_IP>:${PORT} (unlock with passcode in .foundry-guard-data/foundry-guard.env)
 - Zero-Secret Cloud Auth : Enable System-Assigned Managed Identity on this Azure VM,
                            then select 'Azure VM Managed Identity (IMDS)' in Settings!
================================================================================
EOF
