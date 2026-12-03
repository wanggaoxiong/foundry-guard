#!/usr/bin/env bash
# Foundry Guard — Idempotent Cloudflare Tunnel (`cloudflared`) Setup & Public Port Lockdown
# Maps a permanent HTTPS subdomain (e.g. https://fg.listingworker.com) -> http://127.0.0.1:8787
# Zero inbound public port exposure + seamless server migration without touching client configs!
set -euo pipefail

DOMAIN="https://fg.listingworker.com"
PORT="8787"
LOCKDOWN_PUBLIC_PORT="false"
DRY_RUN="false"
TOKEN_FILE=""

usage() {
  cat <<'EOF'
Usage:
  CF_TUNNEL_TOKEN='<token>' ./deploy/setup-cloudflare-tunnel.sh [options]

Options:
  --domain <https://sub.domain.com>  Canonical HTTPS URL registered in Cloudflare Zero Trust (default: https://fg.listingworker.com)
  --port <num>                       Local Foundry Guard port to forward to (default: 8787)
  --token-file <path>                Read Cloudflare Tunnel connector token from a 0600 file instead of CF_TUNNEL_TOKEN env
  --lockdown-public-port             Close public UFW rule for TCP <port> while preserving 127.0.0.1 & docker0 bridge access
  --dry-run                          Validate parameters & print planned steps without modifying system packages
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --domain) DOMAIN="${2%/}"; shift 2 ;;
    --port) PORT="$2"; shift 2 ;;
    --token-file) TOKEN_FILE="$2"; shift 2 ;;
    --lockdown-public-port) LOCKDOWN_PUBLIC_PORT="true"; shift ;;
    --dry-run) DRY_RUN="true"; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage; exit 1 ;;
  esac
done

if [[ "$DOMAIN" != https://* ]]; then
  echo "[fg-cloudflare] Error: --domain must start with https:// (got: ${DOMAIN})" >&2
  exit 1
fi

run_root() {
  if [[ "$(id -u)" -eq 0 ]]; then
    "$@"
  else
    sudo "$@"
  fi
}

if [[ "$DRY_RUN" == "true" ]]; then
  echo "[fg-cloudflare] Dry-run OK: domain=${DOMAIN} -> http://127.0.0.1:${PORT} (lockdown_ufw=${LOCKDOWN_PUBLIC_PORT})"
  exit 0
fi

CF_TOKEN="${CF_TUNNEL_TOKEN:-}"
if [[ -z "$CF_TOKEN" && -n "$TOKEN_FILE" && -f "$TOKEN_FILE" ]]; then
  CF_TOKEN="$(tr -d '[:space:]' < "$TOKEN_FILE")"
fi

if [[ -z "$CF_TOKEN" ]]; then
  echo "[fg-cloudflare] Error: provide Cloudflare Tunnel connector token via CF_TUNNEL_TOKEN='<token>' or --token-file." >&2
  echo "  1. Open Cloudflare Zero Trust -> Networks -> Tunnels -> Create a tunnel (Cloudflared)" >&2
  echo "  2. Add Public Hostname: ${DOMAIN#https://} -> Service: HTTP://127.0.0.1:${PORT}" >&2
  echo "  3. Copy the connector token and re-run this script." >&2
  exit 1
fi

OS_KERNEL="$(uname -s)"
if ! command -v cloudflared >/dev/null 2>&1; then
  echo "[fg-cloudflare] Step 1/3 Installing official cloudflared connector..."
  if [[ "$OS_KERNEL" == "Darwin" ]]; then
    brew install cloudflared
  else
    ARCH_RAW="$(uname -m)"
    DEB_ARCH="amd64"
    [[ "$ARCH_RAW" == "aarch64" || "$ARCH_RAW" == "arm64" ]] && DEB_ARCH="arm64"
    TMP_DEB="$(mktemp /tmp/cloudflared-XXXXXX.deb)"
    trap 'rm -f "$TMP_DEB"' EXIT
    curl -fsSL "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-${DEB_ARCH}.deb" -o "$TMP_DEB"
    run_root dpkg -i "$TMP_DEB"
  fi
else
  echo "[fg-cloudflare] Step 1/3 cloudflared already installed ($(command -v cloudflared)) -> skipping install."
fi

echo "[fg-cloudflare] Step 2/3 Registering persistent cloudflared tunnel daemon..."
run_root cloudflared service install "$CF_TOKEN" || echo "[fg-cloudflare] cloudflared service already registered; restarting..."
if [[ "$OS_KERNEL" == "Linux" ]] && command -v systemctl >/dev/null 2>&1; then
  run_root systemctl enable --now cloudflared
  run_root systemctl restart cloudflared
fi

if [[ "$LOCKDOWN_PUBLIC_PORT" == "true" && "$OS_KERNEL" == "Linux" ]] && command -v ufw >/dev/null 2>&1; then
  if run_root ufw status 2>/dev/null | grep -q "Status: active"; then
    echo "[fg-cloudflare] Step 3/3 Closing public TCP ${PORT} in UFW (keeping 127.0.0.1 & docker0 bridge open)..."
    run_root ufw allow in on docker0 to any port "$PORT" proto tcp >/dev/null 2>&1 || true
    run_root ufw allow from 172.16.0.0/12 to any port "$PORT" proto tcp >/dev/null 2>&1 || true
    run_root ufw delete allow "${PORT}/tcp" >/dev/null 2>&1 || true
    run_root ufw delete allow "${PORT}" >/dev/null 2>&1 || true
  fi
fi

cat <<EOF
================================================================================
 ✓ Cloudflare Tunnel Active: ${DOMAIN} -> http://127.0.0.1:${PORT}
 - Next step: In Foundry Guard Web Console -> 全生态工具与一链入网 -> 固定 HTTPS 域名,
   save '${DOMAIN}' so all onboarding links & Codex configs use HTTPS permanently!
 - Migrate existing employee workstations in 1 command:
   ~/.local/bin/fg-ctl migrate ${DOMAIN}
================================================================================
EOF
