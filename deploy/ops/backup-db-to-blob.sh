#!/usr/bin/env bash
# ==============================================================================
# Foundry Guard — consistent SQLite backup -> Azure Blob Storage (Managed Identity)
#
#   ./deploy/ops/backup-db-to-blob.sh --account <storage-acct> --container <container> \
#       [--prefix foundry-guard] [--data-dir <dir>] [--client-id <user-assigned-MI-client-id>]
#   ./deploy/ops/backup-db-to-blob.sh --install-timer --account ... --container ...   # daily 03:30
#
# - Snapshot via python3 sqlite3 online-backup API (consistent while the service runs)
# - gzip -> PUT Block Blob over HTTPS with an IMDS Managed Identity token (no keys/SAS on disk)
# - Blob: <prefix>/foundry_guard_live-<hostname>-<UTC YYYYmmddTHHMMSSZ>.db.gz
# - NEVER uploads .master.key: escrow it separately in Azure Key Vault (one-time reminder)
# Requires on the VM: system-assigned (or user-assigned) MI with "Storage Blob Data Contributor"
# on the target container. See deploy/ops/README.md.
# ==============================================================================
set -euo pipefail

SCRIPT_PATH="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/$(basename "${BASH_SOURCE[0]}")"
REPO_ROOT="$(cd "$(dirname "$SCRIPT_PATH")/../.." && pwd)"

ACCOUNT=""
CONTAINER=""
PREFIX="foundry-guard"
DATA_DIR="${REPO_ROOT}/.foundry-guard-data"
CLIENT_ID=""
INSTALL_TIMER="false"

UNIT_NAME="foundry-guard-blob-backup"
IMDS_URL="http://169.254.169.254/metadata/identity/oauth2/token?api-version=2018-02-01&resource=https://storage.azure.com/"
X_MS_VERSION="2021-08-06"

log() { printf '[fg-backup] %s\n' "$*"; }
die() { printf '[fg-backup] ERROR: %s\n' "$*" >&2; exit 1; }

usage() {
  sed -n '2,16p' "$SCRIPT_PATH" | sed 's/^# \{0,1\}//'
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --account) ACCOUNT="${2:-}"; shift 2 ;;
    --container) CONTAINER="${2:-}"; shift 2 ;;
    --prefix) PREFIX="${2:-}"; shift 2 ;;
    --data-dir) DATA_DIR="${2:-}"; shift 2 ;;
    --client-id) CLIENT_ID="${2:-}"; shift 2 ;;
    --install-timer) INSTALL_TIMER="true"; shift ;;
    -h|--help) usage; exit 0 ;;
    *) usage >&2; die "unknown argument: $1" ;;
  esac
done

# ---------------------------------------------------------------- validation
[[ -n "$ACCOUNT" ]] || die "--account is required"
[[ -n "$CONTAINER" ]] || die "--container is required"
[[ "$ACCOUNT" =~ ^[a-z0-9]{3,24}$ ]] || die "invalid storage account name: ${ACCOUNT}"
[[ "$CONTAINER" =~ ^[a-z0-9]([a-z0-9-]{1,61})[a-z0-9]$ && "$CONTAINER" != *--* ]] || die "invalid container name: ${CONTAINER}"
PREFIX="${PREFIX#/}"; PREFIX="${PREFIX%/}"
[[ -z "$PREFIX" || "$PREFIX" =~ ^[A-Za-z0-9._/-]+$ ]] || die "invalid --prefix (allowed: A-Z a-z 0-9 . _ / -)"
if [[ -n "$CLIENT_ID" ]]; then
  [[ "$CLIENT_ID" =~ ^[0-9a-fA-F-]{36}$ ]] || die "invalid --client-id (expect a GUID)"
fi
[[ -d "$DATA_DIR" ]] || die "data dir not found: ${DATA_DIR}"
DATA_DIR="$(cd "$DATA_DIR" && pwd -P)"
# Keep the path safe for systemd ExecStart quoting (no quotes, backslashes, % specifiers or $).
[[ "$DATA_DIR" =~ ^[A-Za-z0-9._/@+\ -]+$ ]] || die "unsupported characters in data dir path: ${DATA_DIR}"

# ---------------------------------------------------------------- --install-timer
install_timer() {
  local args=(--account "$ACCOUNT" --container "$CONTAINER" --data-dir "$DATA_DIR")
  [[ -n "$PREFIX" ]] && args+=(--prefix "$PREFIX")
  [[ -n "$CLIENT_ID" ]] && args+=(--client-id "$CLIENT_ID")
  [[ "$SCRIPT_PATH" =~ ^[A-Za-z0-9._/@+\ -]+$ ]] || die "unsupported characters in script path for systemd: ${SCRIPT_PATH}"
  local exec_line="\"${SCRIPT_PATH}\""
  local a
  for a in "${args[@]}"; do
    exec_line+=" \"${a}\""
  done

  local unit_dir run_user="" user_line="" wanted="timers.target" sysctl=(systemctl)
  if [[ "$(id -u)" -eq 0 ]]; then
    run_user="${SUDO_USER:-}"
    if [[ -z "$run_user" ]]; then
      run_user="root"
      log "WARNING: running as root without SUDO_USER; system unit will run as root." >&2
    fi
    unit_dir="/etc/systemd/system"
    user_line="User=${run_user}"
  else
    command -v systemctl >/dev/null 2>&1 || die "systemctl not found"
    unit_dir="${XDG_CONFIG_HOME:-${HOME}/.config}/systemd/user"
    sysctl=(systemctl --user)
    mkdir -p "$unit_dir"
  fi

  local svc="${unit_dir}/${UNIT_NAME}.service" tmr="${unit_dir}/${UNIT_NAME}.timer"
  log "Installing ${UNIT_NAME}.service/.timer in ${unit_dir} (daily 03:30 local, Persistent=true)${run_user:+ as User=${run_user}}"
  cat > "$svc" <<EOF
[Unit]
Description=Foundry Guard SQLite backup to Azure Blob (${ACCOUNT}/${CONTAINER})
Wants=network-online.target
After=network-online.target

[Service]
Type=oneshot
${user_line}
ExecStart=${exec_line}
NoNewPrivileges=yes
Nice=10
EOF
  cat > "$tmr" <<EOF
[Unit]
Description=Daily Foundry Guard SQLite backup to Azure Blob

[Timer]
OnCalendar=*-*-* 03:30:00
Persistent=true
Unit=${UNIT_NAME}.service

[Install]
WantedBy=${wanted}
EOF
  chmod 644 "$svc" "$tmr"
  "${sysctl[@]}" daemon-reload
  "${sysctl[@]}" enable --now "${UNIT_NAME}.timer"
  if [[ "$(id -u)" -ne 0 ]] && command -v loginctl >/dev/null 2>&1; then
    loginctl enable-linger "$(id -un)" >/dev/null 2>&1 || \
      log "Note: run 'sudo loginctl enable-linger $(id -un)' so the user timer fires while logged out."
  fi
  "${sysctl[@]}" list-timers "${UNIT_NAME}.timer" --no-pager 2>/dev/null || true
  log "Timer installed. Test now with: ${sysctl[*]} start ${UNIT_NAME}.service"
}

if [[ "$INSTALL_TIMER" == "true" ]]; then
  install_timer
  exit 0
fi

# ---------------------------------------------------------------- backup
for bin in python3 curl gzip; do
  command -v "$bin" >/dev/null 2>&1 || die "required command not found: ${bin}"
done

DB_PATH="${DATA_DIR}/foundry_guard_live.db"
[[ -f "$DB_PATH" ]] || die "database not found: ${DB_PATH}"

umask 077
WORK_DIR="$(mktemp -d)"
cleanup() { rm -rf "$WORK_DIR"; }
trap cleanup EXIT

HOST_TAG="$(hostname -s 2>/dev/null || hostname)"
HOST_TAG="$(printf '%s' "$HOST_TAG" | tr -c 'A-Za-z0-9.-' '-')"
TS="$(date -u +%Y%m%dT%H%M%SZ)"
BLOB_FILE="foundry_guard_live-${HOST_TAG}-${TS}.db.gz"
BLOB_NAME="${PREFIX:+${PREFIX}/}${BLOB_FILE}"
SNAP="${WORK_DIR}/foundry_guard_live.db"
GZ="${WORK_DIR}/${BLOB_FILE}"
HDR="${WORK_DIR}/auth.hdr"

log "Snapshotting ${DB_PATH} via sqlite3 online-backup API ..."
python3 -I - "$DB_PATH" "$SNAP" <<'PY'
import sqlite3, sys
src = sqlite3.connect(sys.argv[1], timeout=30.0)
dst = sqlite3.connect(sys.argv[2])
try:
    src.backup(dst)
    res = dst.execute("PRAGMA quick_check").fetchone()[0]
finally:
    dst.close()
    src.close()
if res != "ok":
    sys.exit(f"snapshot quick_check failed: {res}")
PY

gzip -9 -c "$SNAP" > "$GZ"
SIZE="$(wc -c < "$GZ" | tr -d ' ')"
log "Compressed snapshot: ${SIZE} bytes"

# Guard rail: only the gzipped DB snapshot is ever uploaded.
case "$GZ" in
  *.master.key*) die "refusing to upload key material" ;;
esac

log "Requesting Managed Identity token from IMDS (resource=https://storage.azure.com/) ..."
TOKEN_URL="$IMDS_URL"
[[ -n "$CLIENT_ID" ]] && TOKEN_URL="${TOKEN_URL}&client_id=${CLIENT_ID}"
# The token goes straight from IMDS -> python -> 0600 header file; it never touches argv, env or stdout.
if ! curl -fsS --max-time 10 --noproxy '*' -H "Metadata: true" "$TOKEN_URL" \
  | python3 -I -c '
import json, os, sys
try:
    tok = json.load(sys.stdin).get("access_token", "")
except Exception:
    tok = ""
if not tok:
    sys.exit("IMDS response did not contain access_token")
fd = os.open(sys.argv[1], os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, "w") as f:
    f.write("Authorization: Bearer " + tok + "\n")
' "$HDR"; then
  die "could not obtain Managed Identity token (is MI enabled on this VM? see deploy/ops/README.md)"
fi

URL="https://${ACCOUNT}.blob.core.windows.net/${CONTAINER}/${BLOB_NAME}"
log "Uploading -> ${URL}"
if ! curl -fsS --max-time 600 --retry 3 --retry-delay 5 -o /dev/null -X PUT \
  -H @"$HDR" \
  -H "x-ms-version: ${X_MS_VERSION}" \
  -H "x-ms-date: $(LC_ALL=C date -u '+%a, %d %b %Y %H:%M:%S GMT')" \
  -H "x-ms-blob-type: BlockBlob" \
  -H "x-ms-blob-content-type: application/gzip" \
  -H "Content-Type: application/gzip" \
  --data-binary @"$GZ" \
  "$URL"; then
  die "upload failed (check RBAC 'Storage Blob Data Contributor' on ${ACCOUNT}/${CONTAINER} and outbound HTTPS)"
fi
log "Backup uploaded: ${BLOB_NAME} (${SIZE} bytes)"

# ---------------------------------------------------------------- one-time master-key escrow reminder
MARKER="${DATA_DIR}/.master-key-escrow-reminded"
if [[ ! -w "$DATA_DIR" ]]; then
  MARKER="${XDG_CONFIG_HOME:-${HOME}/.config}/foundry-guard/master-key-escrow-reminded"
fi
if [[ ! -f "$MARKER" ]]; then
  cat >&2 <<EOF
[fg-backup] REMINDER (shown once): ${DATA_DIR}/.master.key is intentionally NOT uploaded.
[fg-backup]   Without it the encrypted secrets in this DB backup cannot be decrypted after restore.
[fg-backup]   Escrow it separately in Azure Key Vault, e.g. (run interactively; do not log the value):
[fg-backup]     az keyvault secret set --vault-name <kv-name> --name foundry-guard-master-key \\
[fg-backup]       --file ${DATA_DIR}/.master.key --encoding base64
EOF
  mkdir -p "$(dirname "$MARKER")" 2>/dev/null || true
  date -u +%Y-%m-%dT%H:%M:%SZ > "$MARKER" 2>/dev/null || true
fi
