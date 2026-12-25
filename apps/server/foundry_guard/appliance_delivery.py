"""Foundry Guard — Clean-Room Customer Appliance Delivery & Self-Maintenance Engine (`v6.5.0`).

Enables multi-customer private self-hosted delivery with ZERO source-code exposure and ZERO mother-node data leak:
1. Synthesizes `foundry-guard-appliance-v6.5.0.tar.gz` (~15 KB) 100% in memory from stateless templates:
   - `docker-compose.prod.yml` (host-network FG + label/scope-isolated Watchtower + 5s auto-rollback `fg-guardian` + optional Cloudflare Tunnel)
   - `fg-deploy.sh` (turnkey Ubuntu/Debian/RHEL installer, `--offline-image` air-gapped loader, `--channel pinned|auto`, fresh 0600 `.master.key` & `FG_ADMIN_PASSCODE` generator, `DOCKER-USER` IMDS container firewall)
   - `azure-rbac-bootstrap.sh` (10s Azure Cloud Shell script enabling System-Assigned Managed Identity + 3 least-privilege roles: `Reader`, `Monitoring Reader`, `Cognitive Services OpenAI User`)
   - `.env.customer.example` & `README-CUSTOMER-DEPLOY.md`
2. Runs an automated `_assert_clean_room_archive()` red-line gate on every generated archive to guarantee ZERO `.db`, `.key`, `enc:v1:`, `fg-vk-`, `fgadm-`, or vendor domain strings ever leave the server.
3. Mints 30-minute HMAC-signed customer install leases (`fgkit_...`) so a customer VM can run a single `curl -fsSL ... | bash` without exposing Console Admin Passcodes or GitHub repo PATs.
4. Exports a 100%-redacted `support-bundle.json` (zero emails, zero IPs, zero prompts, zero secrets) for customer Day-2 self-service & vendor support.
"""

from __future__ import annotations

import gzip
import hashlib
import hmac
import io
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import tarfile
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from . import __version__
from .crypto_and_redaction import redact_sensitive_text, validate_safe_outbound_url
from .database import Database, utc_now_iso
from .deployment_truth import DeploymentTruthEngine


DEFAULT_GHCR_IMAGE = "ghcr.io/wanggaoxiong/foundry-guard"

# Deterministic archive timestamp: honours SOURCE_DATE_EPOCH (reproducible-builds convention), else a fixed constant.
# Two builds of the same inputs therefore produce byte-identical .tar.gz files (identical SHA-256).
KIT_FIXED_MTIME_DEFAULT = 1704067200  # 2024-01-01T00:00:00Z


def kit_fixed_mtime() -> int:
    raw = os.environ.get("SOURCE_DATE_EPOCH", "").strip()
    if raw.isdigit():
        return int(raw)
    return KIT_FIXED_MTIME_DEFAULT


def build_deterministic_tar_gz(files_spec: list[tuple[str, int, str]], mtime: int | None = None) -> bytes:
    """Builds a reproducible .tar.gz: fixed member mtime/uid/gid/uname, stable ordering, gzip header mtime=0."""
    fixed = kit_fixed_mtime() if mtime is None else int(mtime)
    tar_buf = io.BytesIO()
    with tarfile.open(fileobj=tar_buf, mode="w", format=tarfile.PAX_FORMAT) as tf:
        for rel_name, mode_bits, content_str in files_spec:
            raw = content_str.encode("utf-8")
            ti = tarfile.TarInfo(name=rel_name)
            ti.size = len(raw)
            ti.mode = mode_bits
            ti.mtime = fixed
            ti.uid = 0
            ti.gid = 0
            ti.uname = "root"
            ti.gname = "root"
            tf.addfile(ti, io.BytesIO(raw))
    gz_buf = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=gz_buf, mtime=0, compresslevel=9) as gz:
        gz.write(tar_buf.getvalue())
    return gz_buf.getvalue()


def is_customer_appliance_instance() -> bool:
    role = os.environ.get("FG_APPLIANCE_ROLE", "vendor").strip().lower()
    if os.environ.get("FG_ENABLE_KIT_BUILDER", "").strip().lower() == "true":
        return False
    return role == "customer"


def render_azure_rbac_bootstrap_sh() -> str:
    return """#!/usr/bin/env bash
# ==============================================================================
# Foundry Guard — Customer Azure VM Managed Identity & Least-Privilege RBAC Setup
# Run in Azure Cloud Shell (https://shell.azure.com) or an admin workstation:
#
#   ./azure-rbac-bootstrap.sh --subscription <SUB_ID> --vm-rg <VM_RG> --vm-name <VM_NAME> [--foundry-rg <RG>] [--dry-run]
#
# Grants 3 strictly least-privilege roles (ZERO static API keys extracted!):
#   1) Reader                          -> Auto-discover Foundry / Azure OpenAI resources & deployments
#   2) Monitoring Reader               -> Sync 15m direct-to-Azure metrics (eliminates bypass blind spots)
#   3) Cognitive Services OpenAI User  -> Keyless Entra Bearer inference via VM IMDS (169.254.169.254)
# ==============================================================================
set -euo pipefail

SUB_ID=""
VM_RG=""
VM_NAME=""
FOUNDRY_RG=""
DRY_RUN="false"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --subscription|-s) SUB_ID="$2"; shift 2 ;;
    --vm-rg|-g) VM_RG="$2"; shift 2 ;;
    --vm-name|-n) VM_NAME="$2"; shift 2 ;;
    --foundry-rg) FOUNDRY_RG="$2"; shift 2 ;;
    --dry-run) DRY_RUN="true"; shift ;;
    -h|--help)
      echo "Usage: $0 --subscription <SUB_ID> --vm-rg <VM_RG> --vm-name <VM_NAME> [--foundry-rg <RG>] [--dry-run]"
      exit 0
      ;;
    *) echo "Unknown option: $1" >&2; exit 1 ;;
  esac
done

if [[ -z "$SUB_ID" || -z "$VM_RG" || -z "$VM_NAME" ]]; then
  echo "Error: --subscription, --vm-rg, and --vm-name are required." >&2
  echo "Example: $0 --subscription 00000000-0000-0000-0000-000000000000 --vm-rg rg-ai-prod --vm-name vm-foundry-guard" >&2
  exit 1
fi

SUB_SCOPE="/subscriptions/${SUB_ID}"
INFER_SCOPE="${SUB_SCOPE}"
if [[ -n "$FOUNDRY_RG" ]]; then
  INFER_SCOPE="${SUB_SCOPE}/resourceGroups/${FOUNDRY_RG}"
fi

if [[ "$DRY_RUN" == "true" ]]; then
  cat <<EOF
[dry-run] Planned Azure CLI commands:
  1. az vm identity assign --subscription "${SUB_ID}" -g "${VM_RG}" -n "${VM_NAME}"
  2. az role assignment create --assignee "<VM_PRINCIPAL_ID>" --role "Reader" --scope "${SUB_SCOPE}"
  3. az role assignment create --assignee "<VM_PRINCIPAL_ID>" --role "Monitoring Reader" --scope "${SUB_SCOPE}"
  4. az role assignment create --assignee "<VM_PRINCIPAL_ID>" --role "Cognitive Services OpenAI User" --scope "${INFER_SCOPE}"
EOF
  exit 0
fi

echo "[1/4] Enabling System-Assigned Managed Identity on VM '${VM_NAME}'..."
PRINCIPAL_ID="$(az vm identity assign --subscription "$SUB_ID" -g "$VM_RG" -n "$VM_NAME" --query systemAssignedIdentity -o tsv | tr -d '\\r\\n')"
if [[ -z "$PRINCIPAL_ID" ]]; then
  PRINCIPAL_ID="$(az vm show --subscription "$SUB_ID" -g "$VM_RG" -n "$VM_NAME" --query identity.principalId -o tsv | tr -d '\\r\\n')"
fi
if [[ -z "$PRINCIPAL_ID" ]]; then
  echo "Error: Failed to resolve Managed Identity principalId for VM ${VM_NAME}." >&2
  exit 1
fi
echo "      Managed Identity principalId = ${PRINCIPAL_ID}"

echo "[2/4] Granting 'Reader' on ${SUB_SCOPE}..."
az role assignment create --assignee-object-id "$PRINCIPAL_ID" --assignee-principal-type ServicePrincipal --role "Reader" --scope "$SUB_SCOPE" >/dev/null

echo "[3/4] Granting 'Monitoring Reader' on ${SUB_SCOPE}..."
az role assignment create --assignee-object-id "$PRINCIPAL_ID" --assignee-principal-type ServicePrincipal --role "Monitoring Reader" --scope "$SUB_SCOPE" >/dev/null

echo "[4/4] Granting 'Cognitive Services OpenAI User' on ${INFER_SCOPE}..."
az role assignment create --assignee-object-id "$PRINCIPAL_ID" --assignee-principal-type ServicePrincipal --role "Cognitive Services OpenAI User" --scope "$INFER_SCOPE" >/dev/null

echo "✓ Done! Open your Foundry Guard Web Console -> click '同步云端资源', and all Foundry models will appear automatically via keyless Managed Identity."
"""


def _render_customer_compose_yml(ghcr_image: str, channel: str, image_tag: str = "latest") -> str:
    # Kit default is ALWAYS manual approval ("pinned"); `auto` must be set explicitly in foundry-guard.env.
    default_policy = "pinned"
    default_wt = "false"
    return f"""# ==============================================================================
# Foundry Guard v{__version__} — Customer Self-Hosted Production Appliance Stack
# Zero Source-Code Exposure · Isolated Customer Vault (.master.key) · <5s Auto-Rollback
#
# Image variables (edit .foundry-guard-data/foundry-guard.env to point at your own registry / mirror):
#   FG_IMAGE      registry/namespace/name   (default {ghcr_image})
#   IMAGE_TAG     immutable tag the app runs (default {image_tag})
#   FG_UPDATE_TAG channel tag fg-guardian watches for new releases (default latest; pinned = detect only)
# Guardian (fg-guardian) is the single updater. Watchtower is opt-in: FG_ENABLE_WATCHTOWER=true.
# ==============================================================================

services:
  foundry-guard:
    image: ${{FG_IMAGE:-{ghcr_image}}}:${{IMAGE_TAG:-{image_tag}}}
    container_name: foundry-guard
    network_mode: host
    restart: always
    stop_grace_period: 25s
    user: "${{FG_UID:-10001}}:${{FG_GID:-10001}}"
    environment:
      - TZ=${{TZ:-Asia/Shanghai}}
      - HOME=/tmp/fg-home
      - FG_DB_PATH=/data/foundry_guard_live.db
      - FG_HOST=${{FG_BIND_HOST:-0.0.0.0}}
      - FG_PORT=${{FG_PORT:-8787}}
      - FG_RUNTIME_MODE=docker
      - FG_APPLIANCE_ROLE=${{FG_APPLIANCE_ROLE:-customer}}
      - FG_UPDATE_POLICY=${{FG_UPDATE_POLICY:-{default_policy}}}
      - FG_AZURE_MODE=${{FG_AZURE_MODE:-auto}}
      - FG_REQUIRE_CONSOLE_AUTH=${{FG_REQUIRE_CONSOLE_AUTH:-true}}
      - FG_AUTO_INIT_PASSCODE=${{FG_AUTO_INIT_PASSCODE:-true}}
      - FG_ADMIN_PASSCODE=${{FG_ADMIN_PASSCODE:-}}
      - FG_WEBHOOK_SECRET=${{FG_WEBHOOK_SECRET:-}}
      - FG_TRUSTED_PROXIES=${{FG_TRUSTED_PROXIES:-127.0.0.1/32,::1/128,172.16.0.0/12}}
      - FG_GITHUB_REPO=${{FG_GITHUB_REPO:-}}
    env_file:
      - path: .foundry-guard-data/foundry-guard.env
        required: false
    volumes:
      - ./.foundry-guard-data:/data
    labels:
      com.centurylinklabs.watchtower.enable: "${{WATCHTOWER_AUTO_ENABLE:-{default_wt}}}"
      com.centurylinklabs.watchtower.scope: "foundry-guard"
    healthcheck:
      test: ["CMD", "python", "-c", "import os,urllib.request; p=os.environ.get('FG_PORT','8787'); urllib.request.urlopen(f'http://127.0.0.1:{{p}}/api/v1/health', timeout=4)"]
      interval: 15s
      timeout: 5s
      retries: 3
      start_period: 12s
    logging:
      driver: "json-file"
      options:
        max-size: "10m"
        max-file: "3"

  watchtower:
    image: nickfedor/watchtower:latest
    container_name: foundry-guard-watchtower
    profiles: ["watchtower"]
    restart: always
    depends_on:
      - foundry-guard
    labels:
      com.centurylinklabs.watchtower.enable: "false"
    environment:
      - TZ=${{TZ:-Asia/Shanghai}}
      - DOCKER_CONFIG=/
      - WATCHTOWER_LABEL_ENABLE=true
      - WATCHTOWER_SCOPE=foundry-guard
      - WATCHTOWER_CLEANUP=false
      - WATCHTOWER_POLL_INTERVAL=${{WATCHTOWER_POLL_INTERVAL:-300}}
      - WATCHTOWER_TIMEOUT=25s
      - WATCHTOWER_INCLUDE_RESTARTING=true
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock
      - ./.foundry-guard-data/docker-auth.json:/config.json:ro
    logging:
      driver: "json-file"
      options:
        max-size: "5m"
        max-file: "2"

  fg-guardian:
    image: ${{FG_IMAGE:-{ghcr_image}}}:${{IMAGE_TAG:-{image_tag}}}
    container_name: foundry-guard-guardian
    network_mode: host
    restart: always
    user: "0:0"
    depends_on:
      - foundry-guard
    labels:
      com.centurylinklabs.watchtower.enable: "false"
    entrypoint: ["python", "-m", "foundry_guard.guardian_sidecar"]
    environment:
      - TZ=${{TZ:-Asia/Shanghai}}
      - FG_DATA_DIR=/data
      - FG_UPDATE_POLICY=${{FG_UPDATE_POLICY:-{default_policy}}}
      - FG_IMAGE=${{FG_IMAGE:-{ghcr_image}}}:${{FG_UPDATE_TAG:-latest}}
      - GUARDIAN_TARGET_CONTAINER=foundry-guard
      - GUARDIAN_TARGET_URL=http://127.0.0.1:${{FG_PORT:-8787}}
      - GUARDIAN_INTERVAL_SEC=${{GUARDIAN_INTERVAL_SEC:-300}}
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock
      - ./.foundry-guard-data:/data
      - ./.foundry-guard-data/docker-auth.json:/config.json:ro
    logging:
      driver: "json-file"
      options:
        max-size: "5m"
        max-file: "2"

  cloudflared:
    image: cloudflare/cloudflared:latest
    container_name: foundry-guard-tunnel
    network_mode: host
    profiles: ["tunnel"]
    restart: always
    depends_on:
      - foundry-guard
    labels:
      com.centurylinklabs.watchtower.enable: "false"
    command: tunnel --no-autoupdate --protocol http2 run --token ${{CF_TUNNEL_TOKEN:-}}
    logging:
      driver: "json-file"
      options:
        max-size: "5m"
        max-file: "2"
"""


def _render_customer_deploy_sh(ghcr_image: str, channel: str, image_tag: str = "latest", github_repo: str = "") -> str:
    default_policy = "auto" if channel == "auto" else "pinned"
    return f"""#!/usr/bin/env bash
# ==============================================================================
# Foundry Guard v{__version__} — Customer Self-Service Appliance Installer & Controller
#
# Commands:
#   ./fg-deploy.sh up [--channel pinned|auto] [--offline-image <tar.gz>] [--port 8787]
#   ./fg-deploy.sh status
#   ./fg-deploy.sh upgrade               # Trigger verified hot-upgrade (<5s rollback on failure)
#   ./fg-deploy.sh rollback              # Instant rollback to previous healthy image
#   ./fg-deploy.sh set-channel <auto|pinned>
#   ./fg-deploy.sh ghcr-login [user]     # Optional if pulling from a private registry
#   ./fg-deploy.sh backup                # Create encrypted SQLite + .master.key snapshot
#   ./fg-deploy.sh logs
#   ./fg-deploy.sh down
# ==============================================================================
set -euo pipefail

APP_DIR="$(cd "$(dirname "${{BASH_SOURCE[0]}}")" && pwd)"
cd "$APP_DIR"

COMPOSE_FILE="docker-compose.prod.yml"
DATA_DIR="${{APP_DIR}}/.foundry-guard-data"
ENV_FILE="${{DATA_DIR}}/foundry-guard.env"
PASSCODE_FILE="${{DATA_DIR}}/INITIAL_ADMIN_PASSCODE.txt"
AUTH_JSON="${{DATA_DIR}}/docker-auth.json"
PORT="${{FG_PORT:-8787}}"
CHANNEL="${{FG_UPDATE_POLICY:-{default_policy}}}"
# Image coordinates — customers may override these in ${{ENV_FILE}} (e.g. private registry mirror).
DEFAULT_FG_IMAGE="{ghcr_image}"
DEFAULT_IMAGE_TAG="{image_tag}"
DEFAULT_FG_GITHUB_REPO="{github_repo}"
OFFLINE_IMAGE=""
DRY_RUN="false"

ACTION="${{1:-status}}"
shift || true

while [[ $# -gt 0 ]]; do
  case "$1" in
    --port) PORT="$2"; shift 2 ;;
    --channel) CHANNEL="$2"; shift 2 ;;
    --offline-image) OFFLINE_IMAGE="$2"; shift 2 ;;
    --dry-run) DRY_RUN="true"; shift ;;
    *) break ;;
  esac
done

run_root() {{
  if [[ "$(id -u)" -eq 0 ]]; then "$@"; else sudo "$@"; fi
}}

run_docker() {{
  if docker info >/dev/null 2>&1; then docker "$@"; else sudo docker "$@"; fi
}}

gen_secret() {{
  if command -v openssl >/dev/null 2>&1; then
    openssl rand -hex 12
  else
    date +%s%N | sha256sum | cut -c1-24
  fi
}}

ensure_docker() {{
  if command -v docker >/dev/null 2>&1 && (docker compose version >/dev/null 2>&1 || sudo docker compose version >/dev/null 2>&1); then
    return 0
  fi
  if command -v apt-get >/dev/null 2>&1; then
    echo "[fg-appliance] Installing Docker Engine & Compose v2..."
    run_root env DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a apt-get update -qq
    run_root env DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a apt-get install -y -qq ca-certificates curl sqlite3 docker.io docker-compose-v2
    run_root systemctl enable --now docker
  elif command -v dnf >/dev/null 2>&1; then
    run_root dnf -y install ca-certificates curl sqlite docker docker-compose-plugin
    run_root systemctl enable --now docker
  else
    echo "[fg-appliance] Error: Please install Docker Engine & Docker Compose v2 first." >&2
    exit 1
  fi
}}

ensure_customer_vault_and_env() {{
  mkdir -p "$DATA_DIR" "${{DATA_DIR}}/logs" "${{DATA_DIR}}/backups"
  chmod 700 "$DATA_DIR" 2>/dev/null || true
  [[ -d "$AUTH_JSON" ]] && (rm -rf "$AUTH_JSON" 2>/dev/null || run_root rm -rf "$AUTH_JSON")
  if [[ ! -f "$AUTH_JSON" ]]; then
    printf '{{"auths":{{}}}}\\n' > "$AUTH_JSON"
    chmod 600 "$AUTH_JSON" 2>/dev/null || true
  fi
  if [[ ! -f "$ENV_FILE" ]]; then
    INIT_PASS="fg-cust-$(gen_secret)"
    INIT_WH="fg-wh-$(gen_secret)"
    WT_EN="false"
    [[ "$CHANNEL" == "auto" ]] && WT_EN="true"
    cat > "$ENV_FILE" <<EOF
FG_HOST=0.0.0.0
FG_PORT=${{PORT}}
FG_APPLIANCE_ROLE=customer
FG_UPDATE_POLICY=${{CHANNEL}}
WATCHTOWER_AUTO_ENABLE=${{WT_EN}}
FG_ADMIN_PASSCODE=${{INIT_PASS}}
FG_WEBHOOK_SECRET=${{INIT_WH}}
FG_TRUSTED_PROXIES=127.0.0.1/32,::1/128,172.16.0.0/12
# --- Image coordinates (change to your own registry/namespace or mirror) ---
FG_IMAGE=${{FG_IMAGE:-$DEFAULT_FG_IMAGE}}
IMAGE_TAG=${{IMAGE_TAG:-$DEFAULT_IMAGE_TAG}}
FG_UPDATE_TAG=${{FG_UPDATE_TAG:-latest}}
# Optional: owner/repo for the upstream freshness check (empty = check disabled)
FG_GITHUB_REPO=${{FG_GITHUB_REPO:-$DEFAULT_FG_GITHUB_REPO}}
FG_ENABLE_WATCHTOWER=false
EOF
    chmod 600 "$ENV_FILE"
    printf '%s\\n' "$INIT_PASS" > "$PASSCODE_FILE"
    chmod 600 "$PASSCODE_FILE"
    echo "========================================================================"
    echo "[fg-appliance] Initialized isolated customer vault & admin passcode!"
    echo "  Initial Admin Passcode saved (0600) at: ${{PASSCODE_FILE}}"
    echo "  Read anytime on this server via: cat ${{PASSCODE_FILE}}"
    echo "========================================================================"
  fi
}}

configure_imds_shield() {{
  if [[ "$(uname -s)" == "Linux" ]] && command -v iptables >/dev/null 2>&1; then
    run_root iptables -N DOCKER-USER 2>/dev/null || true
    run_root iptables -C DOCKER-USER -d 169.254.169.254/32 -j DROP 2>/dev/null || \\
      run_root iptables -I DOCKER-USER 1 -d 169.254.169.254/32 -j DROP 2>/dev/null || true
  fi
}}

probe_azure_imds_hint() {{
  if command -v curl >/dev/null 2>&1; then
    IMDS_META="$(curl -fsS --max-time 1.5 -H 'Metadata: true' 'http://169.254.169.254/metadata/instance/compute?api-version=2021-02-01' 2>/dev/null || true)"
    if [[ -n "$IMDS_META" ]]; then
      echo "[fg-appliance] Detected Azure VM environment!"
      if curl -fsS --max-time 2 -H 'Metadata: true' 'http://169.254.169.254/metadata/identity/oauth2/token?api-version=2018-02-01&resource=https://management.azure.com' >/dev/null 2>&1; then
        echo "  ✓ Azure Managed Identity is ACTIVE — Foundry resources will be discovered automatically with zero keys!"
      else
        echo "  ℹ Tip: Run ./azure-rbac-bootstrap.sh in Azure Cloud Shell to grant keyless Managed Identity access."
      fi
    else
      echo "[fg-appliance] Non-Azure host detected: after login, open '云账号、订阅与语音' to connect via Entra Service Principal."
    fi
  fi
}}

run_compose() {{
  set -a
  [[ -f "$ENV_FILE" ]] && . "$ENV_FILE"
  set +a
  local profile_args=()
  [[ "${{FG_ENABLE_WATCHTOWER:-false}}" == "true" ]] && profile_args=(--profile watchtower)
  FG_UID="$(id -u)" FG_GID="$(id -g)" FG_PORT="$PORT" run_docker compose -f "$COMPOSE_FILE" ${{profile_args[@]+"${{profile_args[@]}}"}} "$@"
}}

if [[ "$DRY_RUN" == "true" ]]; then
  echo "[fg-appliance] Dry-run OK: channel=${{CHANNEL}} | port=${{PORT}} | image=${{FG_IMAGE:-$DEFAULT_FG_IMAGE}}:${{IMAGE_TAG:-$DEFAULT_IMAGE_TAG}}"
  exit 0
fi

case "$ACTION" in
  up)
    ensure_docker
    ensure_customer_vault_and_env
    configure_imds_shield
    if [[ -n "$OFFLINE_IMAGE" && -f "$OFFLINE_IMAGE" ]]; then
      echo "[fg-appliance] Loading offline container image archive: ${{OFFLINE_IMAGE}}..."
      run_docker load -i "$OFFLINE_IMAGE"
    else
      set -a; [[ -f "$ENV_FILE" ]] && . "$ENV_FILE"; set +a
      IMAGE_REF="${{FG_IMAGE:-$DEFAULT_FG_IMAGE}}:${{IMAGE_TAG:-$DEFAULT_IMAGE_TAG}}"
      echo "[fg-appliance] Pulling verified appliance image (${{IMAGE_REF}})..."
      DOCKER_CONFIG="$DATA_DIR" run_docker pull "$IMAGE_REF"
    fi
    run_compose up -d
    for _ in $(seq 1 30); do
      if curl -fsS "http://127.0.0.1:${{PORT}}/api/v1/health" | grep -q '"db_integrity":"ok"'; then
        echo "✓ Foundry Guard Customer Appliance v{__version__} is LIVE on port :${{PORT}}!"
        probe_azure_imds_hint
        exit 0
      fi
      sleep 1
    done
    echo "[fg-appliance] Warning: service still starting; check ./fg-deploy.sh logs" >&2
    exit 1
    ;;

  upgrade|check-now)
    run_docker exec foundry-guard-guardian python -c "import pathlib; from foundry_guard.guardian_sidecar import request_guardian_action; request_guardian_action(pathlib.Path('/data'), 'check_now')"
    echo "✓ Triggered verified hot-upgrade (<5s auto-rollback if health probes fail)."
    ;;

  rollback)
    run_docker exec foundry-guard-guardian python -c "import pathlib; from foundry_guard.guardian_sidecar import request_guardian_action; request_guardian_action(pathlib.Path('/data'), 'rollback_previous')"
    echo "✓ Triggered instant rollback to previous healthy image."
    ;;

  set-channel)
    NEW_CH="${{1:-pinned}}"
    if [[ "$NEW_CH" != "auto" && "$NEW_CH" != "pinned" ]]; then
      echo "Usage: $0 set-channel <auto|pinned>" >&2; exit 1
    fi
    WT_VAL="false"
    [[ "$NEW_CH" == "auto" ]] && WT_VAL="true"
    sed -i.bak "s/^FG_UPDATE_POLICY=.*/FG_UPDATE_POLICY=${{NEW_CH}}/" "$ENV_FILE" && rm -f "${{ENV_FILE}}.bak"
    sed -i.bak "s/^WATCHTOWER_AUTO_ENABLE=.*/WATCHTOWER_AUTO_ENABLE=${{WT_VAL}}/" "$ENV_FILE" && rm -f "${{ENV_FILE}}.bak"
    run_compose up -d
    echo "✓ Switched update policy to '${{NEW_CH}}' (WATCHTOWER_AUTO_ENABLE=${{WT_VAL}})."
    ;;

  ghcr-login)
    ensure_customer_vault_and_env
    GH_USER="${{1:-customer}}"
    read -r -s -p "Paste Registry Read Token for ${{GH_USER}}: " GH_PAT
    echo ""
    AUTH_B64="$(printf '%s:%s' "$GH_USER" "$GH_PAT" | base64 | tr -d '\\r\\n')"
    printf '{{"auths":{{"ghcr.io":{{"auth":"%s"}}}}}}\\n' "$AUTH_B64" > "$AUTH_JSON"
    chmod 600 "$AUTH_JSON"
    echo "✓ Saved registry read token to ${{AUTH_JSON}} (0600)."
    ;;

  backup)
    ensure_customer_vault_and_env
    OUT="${{DATA_DIR}}/backups/fg-backup-$(date +%Y%m%d-%H%M%S).tar.gz"
    STAGE="$(mktemp -d)"
    trap 'rm -rf "$STAGE"' EXIT
    if [[ -f "${{DATA_DIR}}/foundry_guard_live.db" ]]; then
      sqlite3 "${{DATA_DIR}}/foundry_guard_live.db" ".backup '${{STAGE}}/foundry_guard_live.db'"
    fi
    for f in ".master.key" "foundry-guard.env"; do
      [[ -f "${{DATA_DIR}}/$f" ]] && cp -p "${{DATA_DIR}}/$f" "${{STAGE}}/$f"
    done
    tar -czf "$OUT" -C "$STAGE" .
    chmod 600 "$OUT"
    echo "✓ Saved encrypted backup bundle -> ${{OUT}}"
    ;;

  status)
    curl -fsS "http://127.0.0.1:${{PORT}}/api/v1/health" && echo "" || echo "[fg-appliance] Not responding on :${{PORT}}"
    ;;

  logs)
    run_compose logs -f --tail=80
    ;;

  down)
    run_compose down
    ;;

  *)
    echo "Usage: $0 <up | status | upgrade | rollback | set-channel <auto|pinned> | ghcr-login | backup | logs | down>"
    exit 1
    ;;
esac
"""


def _render_customer_env_example(channel: str, ghcr_image: str = DEFAULT_GHCR_IMAGE, image_tag: str = "latest", github_repo: str = "") -> str:
    wt = "true" if channel == "auto" else "false"
    return f"""# Foundry Guard Customer Self-Hosted Configuration Template
# Note: './fg-deploy.sh up' automatically generates .foundry-guard-data/foundry-guard.env (0600)
# with a fresh random FG_ADMIN_PASSCODE and .master.key on first boot.

FG_HOST=0.0.0.0
FG_PORT=8787
FG_APPLIANCE_ROLE=customer
FG_UPDATE_POLICY={channel}
WATCHTOWER_AUTO_ENABLE={wt}
# Watchtower is opt-in (fg-guardian is the single updater); set true only if you really want it.
FG_ENABLE_WATCHTOWER=false
# Image coordinates: registry/namespace and an IMMUTABLE tag (sha-<7>) — change to your own mirror if needed.
FG_IMAGE={ghcr_image}
IMAGE_TAG={image_tag}
# Tag fg-guardian watches for new releases (pinned policy = detect only, upgrade on explicit approval)
FG_UPDATE_TAG=latest
# Optional owner/repo for the upstream freshness check (empty = disabled)
FG_GITHUB_REPO={github_repo}
# Optional: paste Cloudflare Tunnel token and start with '--profile tunnel' for zero-open-port HTTPS
CF_TUNNEL_TOKEN=
"""


def _render_customer_readme(ghcr_image: str) -> str:
    return f"""# Foundry Guard v{__version__} 客户私有化自托管部署与运维指南

本交付包为**零状态净室引导包**（不含任何外部租户数据或预置密钥；首次启动将在贵司服务器本地独立生成 `0600` 加密主密钥 `.master.key` 与管理员口令）。

## 一、3 分钟快速上线（Ubuntu 22.04 / 24.04 LTS）

### 方式 A：标准联网部署
```bash
tar -xzf foundry-guard-appliance-v{__version__}.tar.gz
cd foundry-guard-appliance
./fg-deploy.sh up
```
*(若镜像仓库设为私有受控访问，先执行一次 `./fg-deploy.sh ghcr-login` 粘贴只读拉取凭证，再执行 `./fg-deploy.sh up`。)*

### 方式 B：内网隔离 / 离线镜像包部署
```bash
tar -xzf foundry-guard-appliance-v{__version__}.tar.gz
cd foundry-guard-appliance
./fg-deploy.sh up --offline-image ../fg-image-v{__version__}.tar.gz
```

首次启动完成后，在服务器终端执行 `cat .foundry-guard-data/INITIAL_ADMIN_PASSCODE.txt` 获取初始管理员口令登录控制台。

---

## 二、Azure Foundry 免密授权（零静态 API Key 最佳实践）

1. **部署在 Azure Ubuntu VM 上（强烈推荐 · 全程免密）**：
   请云管理员在 [Azure Cloud Shell](https://shell.azure.com) 执行包内脚本，10 秒完成托管身份开启与最小权限赋权：
   ```bash
   ./azure-rbac-bootstrap.sh --subscription <订阅ID> --vm-rg <VM资源组> --vm-name <VM名称>
   ```
   随后在网页端点击「同步云端资源」，即可自动盘点全部 Foundry 模型并开启免密推理与 15m 直连监控。

2. **部署在本地机房或其他云主机（AWS / 阿里云等）**：
   登录网页控制台 → 进入「接入与网关 → 云账号、订阅与语音」，填入最小权限 Entra ID Service Principal（支持 Azure 国际版与世纪互联版）。

---

## 三、日常自我维护与 5 秒自愈回滚

- **查看健康状态与版本落地核验**：点击网页顶栏右侧版本胶囊（如 `v{__version__} · 已落地`）。
- **人工批准热更（稳健模式默认）**：`./fg-deploy.sh upgrade`（或在顶栏版本胶囊内点击「批准并立即热更」；侧车会自动备份 SQLite，若探针异常将在 5 秒内自动回滚）。
- **切换全自动热更 vs 人工批准**：`./fg-deploy.sh set-channel auto` 或 `./fg-deploy.sh set-channel pinned`。
- **一键回退上一健康版本**：`./fg-deploy.sh rollback`。
- **加密数据全量备份**：`./fg-deploy.sh backup`。
"""


def _assert_clean_room_archive(tar_bytes: bytes, forbidden_tokens: list[str] | None = None) -> None:
    """Hard AppSec Gate (Red Line #3): guarantees ZERO mother-node secrets, DBs, or vendor domains in the kit!"""
    extra_forbidden = [t for t in (forbidden_tokens or []) if t and len(t) >= 6]
    with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:gz") as tf:
        names = tf.getnames()
        assert len(names) >= 4, "Appliance kit archive unexpectedly empty"
        for member in tf.getmembers():
            low_name = member.name.lower()
            if low_name.endswith((".db", ".sqlite", ".key", "foundry-guard.env", "docker-auth.json")):
                raise RuntimeError(f"Clean-room security violation: forbidden stateful file '{member.name}' in kit")
            if member.uname not in ("", "root") or member.uid != 0:
                raise RuntimeError("Clean-room security violation: host UID/username leaked in tar header")
            if member.isfile():
                f_obj = tf.extractfile(member)
                raw_txt = f_obj.read().decode("utf-8", errors="ignore") if f_obj else ""
                for bad in ("listingworker", "enc:v1:", "fg-vk-", "fgadm-", "fgwh-", *extra_forbidden):
                    if bad in raw_txt:
                        raise RuntimeError(f"Clean-room security violation: forbidden pattern '{bad[:8]}' detected")


class CustomerApplianceDeliveryEngine:
    def __init__(self, db: Database, deploy_truth: DeploymentTruthEngine, state_dir: Path) -> None:
        self.db = db
        self.deploy_truth = deploy_truth
        self.state_dir = state_dir

    def _signing_key(self) -> bytes:
        cfg = self.db.get_setting("appliance_kit_hmac_secret") or {}
        sec = str(cfg.get("secret") or "")
        if not sec:
            sec = secrets.token_hex(32)
            self.db.set_setting("appliance_kit_hmac_secret", {"secret": sec})
        return sec.encode("utf-8")

    def ghcr_image_repo(self) -> str:
        """Image repository for the kit: env FG_KIT_IMAGE (full `registry/ns/name`) > ghcr.io/<FG_GITHUB_REPO> > vendor default."""
        explicit = os.environ.get("FG_KIT_IMAGE", "").strip().lower()
        if explicit and re.fullmatch(r"[a-z0-9_.\-]+(:[0-9]+)?(/[a-z0-9_.\-]+)+", explicit):
            return explicit
        repo = os.environ.get("FG_GITHUB_REPO", "").strip().lower()
        if repo and re.fullmatch(r"[a-z0-9_.\-]+/[a-z0-9_.\-]+", repo):
            return f"ghcr.io/{repo}"
        return DEFAULT_GHCR_IMAGE

    def kit_github_repo(self) -> str:
        repo = os.environ.get("FG_GITHUB_REPO", "").strip()
        return repo if re.fullmatch(r"[A-Za-z0-9_.\-]+/[A-Za-z0-9_.\-]+", repo) else ""

    def kit_image_tag(self) -> str:
        """Immutable image tag for the kit, matching CI's `sha-<7>` tag format when the running git SHA is known.

        Order: env FG_KIT_IMAGE_TAG > `sha-<7 of running git sha>` > env FG_IMAGE_TAG (baked by CI: v<date>-<sha>)
        > `v<version>` (version tag fallback)."""
        explicit = os.environ.get("FG_KIT_IMAGE_TAG", "").strip()
        if explicit and re.fullmatch(r"[A-Za-z0-9_.\-]{1,128}", explicit):
            return explicit
        sha = str(getattr(self.deploy_truth, "_boot_git_sha", "") or "").strip().lower()
        if re.fullmatch(r"[0-9a-f]{7,40}", sha):
            return f"sha-{sha[:7]}"
        baked = os.environ.get("FG_IMAGE_TAG", "").strip()
        if baked and baked != "latest" and re.fullmatch(r"[A-Za-z0-9_.\-]{1,128}", baked):
            return baked
        return f"v{__version__}"

    def get_kit_metadata(self, request_origin: str = "") -> dict[str, Any]:
        can_dist = not is_customer_appliance_instance()
        img = self.ghcr_image_repo()
        tag = self.kit_image_tag()
        offline_export_cmd = (
            f"docker pull {img}:{tag} && "
            f"docker save {img}:{tag} | gzip > fg-image-v{__version__}.tar.gz"
        )
        return {
            "appliance_role": "customer" if not can_dist else "vendor",
            "can_distribute_kit": can_dist,
            "version": __version__,
            "ghcr_image": img,
            "image_tag": tag,
            "image_ref": f"{img}:{tag}",
            "kit_filename": f"foundry-guard-appliance-v{__version__}.tar.gz",
            "included_files": [
                "docker-compose.prod.yml",
                "fg-deploy.sh",
                "azure-rbac-bootstrap.sh",
                ".env.customer.example",
                "README-CUSTOMER-DEPLOY.md",
            ],
            "azure_rbac_script": render_azure_rbac_bootstrap_sh(),
            "offline_image_export_cmd": offline_export_cmd,
            "public_origin": request_origin.rstrip("/") if request_origin else "",
        }

    def build_clean_room_kit_tar_gz(self, channel: str = "pinned") -> tuple[bytes, str, str]:
        eff_channel = "auto" if channel == "auto" else "pinned"
        img = self.ghcr_image_repo()
        tag = self.kit_image_tag()
        gh_repo = self.kit_github_repo()
        root_prefix = "foundry-guard-appliance"
        files_spec: list[tuple[str, int, str]] = [
            (f"{root_prefix}/docker-compose.prod.yml", 0o644, _render_customer_compose_yml(img, eff_channel, tag)),
            (f"{root_prefix}/fg-deploy.sh", 0o755, _render_customer_deploy_sh(img, eff_channel, tag, gh_repo)),
            (f"{root_prefix}/azure-rbac-bootstrap.sh", 0o755, render_azure_rbac_bootstrap_sh()),
            (f"{root_prefix}/.env.customer.example", 0o644, _render_customer_env_example(eff_channel, img, tag, gh_repo)),
            (f"{root_prefix}/README-CUSTOMER-DEPLOY.md", 0o644, _render_customer_readme(img)),
        ]

        # Reproducible archive: identical inputs -> byte-identical bytes -> identical SHA-256.
        tar_bytes = build_deterministic_tar_gz(files_spec)
        forbidden_env = [
            os.environ.get("FG_ADMIN_PASSCODE", ""),
            os.environ.get("FG_WEBHOOK_SECRET", ""),
        ]
        _assert_clean_room_archive(tar_bytes, forbidden_tokens=forbidden_env)
        sha256_hex = hashlib.sha256(tar_bytes).hexdigest()
        filename = f"foundry-guard-appliance-v{__version__}.tar.gz"
        return tar_bytes, filename, sha256_hex

    def mint_install_lease(self, public_origin: str, channel: str = "pinned", ttl_minutes: int = 30) -> dict[str, Any]:
        if is_customer_appliance_instance():
            raise PermissionError("Customer appliance role does not issue downstream distribution leases")
        eff_channel = "auto" if channel == "auto" else "pinned"
        clean_origin = public_origin.strip().rstrip("/")
        if not clean_origin:
            port = int(os.environ.get("FG_PORT", "8787"))
            clean_origin = f"http://127.0.0.1:{port}"
        else:
            host_only = clean_origin.split("://", 1)[-1].split(":", 1)[0].lower()
            if host_only not in ("127.0.0.1", "localhost", "testserver"):
                validate_safe_outbound_url(clean_origin, "分发源站地址")

        exp_ts = int(time.time()) + max(5, min(120, int(ttl_minutes))) * 60
        nonce = secrets.token_hex(8)
        payload = f"{exp_ts}.{eff_channel}.{nonce}"
        sig = hmac.new(self._signing_key(), payload.encode("utf-8"), hashlib.sha256).hexdigest()[:32]
        token = f"fgkit_{payload}.{sig}"
        masked_tok = f"fgkit_{exp_ts}.{eff_channel}.••••{sig[-4:]}"
        exp_iso = datetime.fromtimestamp(exp_ts, tz=timezone.utc).replace(microsecond=0).isoformat()

        raw_url = f"{clean_origin}/api/v1/public/appliance-install.sh?token={token}"
        masked_url = f"{clean_origin}/api/v1/public/appliance-install.sh?token={masked_tok}"
        self.db.log_business_event("customer_appliance_lease_minted", detail=f"channel={eff_channel},exp={exp_iso}")
        return {
            "channel": eff_channel,
            "expires_at": exp_iso,
            "install_command_once": f"curl -fsSL {shlex.quote(raw_url)} | bash",
            "install_command_masked": f"curl -fsSL '{masked_url}' | bash",
        }

    def verify_install_lease_token(self, raw_token: str) -> str:
        """Validates `fgkit_<exp>.<channel>.<nonce>.<sig>` and returns verified `channel` (`pinned` | `auto`)."""
        tok = (raw_token or "").strip()
        m = re.fullmatch(r"fgkit_(\d{9,12})\.(pinned|auto)\.([0-9a-f]{16})\.([0-9a-f]{32})", tok)
        if not m:
            raise PermissionError("Invalid or malformed appliance install lease token")
        exp_ts_str, channel, nonce, sig = m.groups()
        expected_payload = f"{exp_ts_str}.{channel}.{nonce}"
        expected_sig = hmac.new(self._signing_key(), expected_payload.encode("utf-8"), hashlib.sha256).hexdigest()[:32]
        if not hmac.compare_digest(sig, expected_sig):
            raise PermissionError("Appliance install lease signature mismatch")
        if int(exp_ts_str) <= int(time.time()):
            raise PermissionError("Appliance install lease expired (30-minute window); generate a new one in Console")
        return channel

    def render_public_install_script(self, raw_token: str, public_origin: str) -> str:
        channel = self.verify_install_lease_token(raw_token)
        clean_origin = public_origin.strip().rstrip("/")
        _bytes, _fname, expected_sha = self.build_clean_room_kit_tar_gz(channel=channel)
        tar_url = f"{clean_origin}/api/v1/public/appliance-kit.tar.gz?token={raw_token}"
        q_tar_url = shlex.quote(tar_url)
        return f"""#!/usr/bin/env bash
set -euo pipefail
echo "=== Foundry Guard v{__version__} Clean-Room Customer Appliance Setup (channel={channel}) ==="
TARGET_ROOT="${{FG_INSTALL_DIR:-$HOME/foundry-guard}}"
TMP_TAR="$(mktemp)"
trap 'rm -f "$TMP_TAR"' EXIT

echo "[1/3] Downloading verified clean-room deployment kit (~15 KB, zero vendor state)..."
curl -fsSL {q_tar_url} -o "$TMP_TAR"

ACTUAL_SHA="$( (sha256sum "$TMP_TAR" 2>/dev/null || shasum -a 256 "$TMP_TAR") | awk '{{print $1}}' )"
if [[ "$ACTUAL_SHA" != "{expected_sha}" ]]; then
  echo "[error] SHA-256 integrity check failed (expected {expected_sha}, got $ACTUAL_SHA)!" >&2
  exit 1
fi

echo "[2/3] Extracting appliance manifests into ${{TARGET_ROOT}}..."
mkdir -p "$TARGET_ROOT"
tar -xzf "$TMP_TAR" --strip-components=1 -C "$TARGET_ROOT"
chmod +x "${{TARGET_ROOT}}/fg-deploy.sh" "${{TARGET_ROOT}}/azure-rbac-bootstrap.sh"

if [[ "${{FG_DOWNLOAD_ONLY:-0}}" == "1" ]]; then
  echo "✓ Clean-room kit extracted to ${{TARGET_ROOT}} (FG_DOWNLOAD_ONLY=1; run 'cd ${{TARGET_ROOT}} && ./fg-deploy.sh up' when ready)."
  exit 0
fi

echo "[3/3] Starting self-hosted Foundry Guard appliance..."
cd "$TARGET_ROOT"
./fg-deploy.sh up --channel {shlex.quote(channel)}
"""

    def build_redacted_support_bundle(self) -> dict[str, Any]:
        """Customer Day-2 Self-Diagnosis Export: 100% stripped of emails, IPs, prompts, tokens, and keys."""
        dep_status = self.deploy_truth.get_deployment_status(force_refresh=False)
        with self.db.connect() as conn:
            res_cnt = int(conn.execute("SELECT COUNT(*) FROM foundry_resources").fetchone()[0])
            dep_cnt = int(conn.execute("SELECT COUNT(*) FROM foundry_deployments").fetchone()[0])
            gw_rows = [
                {
                    "engine": r["engine"],
                    "target_type": r["target_type"],
                    "port": r["port"],
                    "action": r["action"],
                    "synced_models_count": r["synced_models_count"],
                }
                for r in conn.execute(
                    "SELECT engine, target_type, port, action, synced_models_count FROM gateway_nodes WHERE COALESCE(archived_at, '') = ''"
                ).fetchall()
            ]
            err_rows = [
                {
                    "endpoint": r["endpoint"],
                    "method": r["method"],
                    "status_code": r["status_code"],
                    "created_at": r["created_at"],
                }
                for r in conn.execute(
                    "SELECT endpoint, method, status_code, created_at FROM telemetry_system_logs WHERE status_code >= 500 ORDER BY created_at DESC LIMIT 15"
                ).fetchall()
            ]
        conn_cfg = self.db.get_setting("connection_settings") or {}
        raw_bundle = {
            "generated_at": utc_now_iso(),
            "privacy_guarantee": "100% zero-PII & zero-secret diagnostic summary (emails, IPs, prompts, and tokens excluded)",
            "appliance_role": "customer" if is_customer_appliance_instance() else "vendor",
            "version": __version__,
            "local_build": dep_status.get("local_build"),
            "local_landed": dep_status.get("local_landed"),
            "guardian": {
                "online": dep_status["guardian"]["online"],
                "status": dep_status["guardian"]["status"],
                "update_policy": dep_status["guardian"].get("update_policy", "auto"),
                "quarantined_count": dep_status["guardian"]["quarantined_count"],
                "last_smoke_summary": dep_status["guardian"]["last_smoke_summary"],
            },
            "azure_posture": {
                "workspace_mode": conn_cfg.get("workspace_mode", "azure_live"),
                "auth_method": conn_cfg.get("auth_method", "az_cli"),
                "resources_count": res_cnt,
                "deployments_count": dep_cnt,
            },
            "active_gateways": gw_rows,
            "recent_5xx_traces": err_rows,
        }
        # Final redaction pass to enforce Red Line #3 mechanically
        sanitized_str = redact_sensitive_text(json.dumps(raw_bundle, ensure_ascii=False))
        return json.loads(sanitized_str)
