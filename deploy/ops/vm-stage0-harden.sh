#!/usr/bin/env bash
# ==============================================================================
# Foundry Guard — Stage-0 VM hardening (Ubuntu/Debian on Azure)
#
#   ./deploy/ops/vm-stage0-harden.sh          # DRY-RUN: report only, change nothing
#   ./deploy/ops/vm-stage0-harden.sh --yes    # apply: apt upgrade + unattended security upgrades
#
# Idempotent. Mutating steps need root (uses sudo automatically when not root).
# Reports: pending reboot, listening TCP ports (warns on public 8787/18787), ufw status.
# Never enables ufw (Azure NSG is the authoritative network boundary).
# ==============================================================================
set -euo pipefail

APPLY="false"
for arg in "$@"; do
  case "$arg" in
    --yes|-y) APPLY="true" ;;
    -h|--help)
      sed -n '2,12p' "$0" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *) echo "Unknown argument: $arg (use --yes to apply, no args for dry-run)" >&2; exit 2 ;;
  esac
done

log()  { printf '[stage0] %s\n' "$*"; }
warn() { printf '[stage0] WARNING: %s\n' "$*" >&2; }

SUDO=()
if [[ "$(id -u)" -ne 0 ]]; then
  if command -v sudo >/dev/null 2>&1; then
    SUDO=(sudo)
  elif [[ "$APPLY" == "true" ]]; then
    echo "[stage0] Error: --yes requires root or sudo." >&2
    exit 1
  fi
fi
as_root() { "${SUDO[@]+"${SUDO[@]}"}" "$@"; }
# Read-only reporting: never prompt for a password; fall back to unprivileged output.
as_root_ro() {
  if [[ "$(id -u)" -eq 0 ]]; then
    "$@"
  elif command -v sudo >/dev/null 2>&1 && sudo -n true >/dev/null 2>&1; then
    sudo -n "$@"
  else
    "$@"
  fi
}

if [[ "$APPLY" == "true" ]]; then
  log "Mode: APPLY (--yes)"
else
  log "Mode: DRY-RUN (no changes will be made; re-run with --yes to apply)"
fi

if ! command -v apt-get >/dev/null 2>&1; then
  warn "apt-get not found; package steps are Ubuntu/Debian only and will be skipped."
fi

APT_ENV=(env DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a)
AUTO_UPGRADES_FILE="/etc/apt/apt.conf.d/20auto-upgrades"
AUTO_UPGRADES_CONTENT='APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
'

# ---------------------------------------------------------------------------
# 1. Package updates
# ---------------------------------------------------------------------------
if command -v apt-get >/dev/null 2>&1; then
  if [[ "$APPLY" == "true" ]]; then
    log "Step 1/5 apt-get update && apt-get -y upgrade ..."
    as_root "${APT_ENV[@]}" apt-get update -q
    as_root "${APT_ENV[@]}" apt-get -y -q -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold upgrade
  else
    log "Step 1/5 [dry-run] would run: apt-get update && apt-get -y upgrade"
    log "         currently upgradable (from cached package lists, may be stale):"
    apt list --upgradable 2>/dev/null | sed -n '2,$p' | sed 's/^/           /' | head -n 50 || true
  fi
fi

# ---------------------------------------------------------------------------
# 2. Unattended security upgrades
# ---------------------------------------------------------------------------
if command -v apt-get >/dev/null 2>&1; then
  UU_INSTALLED="false"
  if dpkg-query -W -f='${Status}' unattended-upgrades 2>/dev/null | grep -q "install ok installed"; then
    UU_INSTALLED="true"
  fi
  CURRENT_AUTO=""
  [[ -r "$AUTO_UPGRADES_FILE" ]] && CURRENT_AUTO="$(cat "$AUTO_UPGRADES_FILE")"
  if [[ "$APPLY" == "true" ]]; then
    if [[ "$UU_INSTALLED" != "true" ]]; then
      log "Step 2/5 Installing unattended-upgrades ..."
      as_root "${APT_ENV[@]}" apt-get install -y -q unattended-upgrades
    else
      log "Step 2/5 unattended-upgrades already installed."
    fi
    if [[ "${CURRENT_AUTO}"$'\n' == "$AUTO_UPGRADES_CONTENT" ]]; then
      log "         ${AUTO_UPGRADES_FILE} already configured."
    else
      log "         Writing ${AUTO_UPGRADES_FILE} (Update-Package-Lists=1, Unattended-Upgrade=1) ..."
      printf '%s' "$AUTO_UPGRADES_CONTENT" | as_root tee "$AUTO_UPGRADES_FILE" >/dev/null
      as_root chmod 644 "$AUTO_UPGRADES_FILE"
    fi
    if command -v systemctl >/dev/null 2>&1; then
      as_root systemctl enable --now unattended-upgrades.service >/dev/null 2>&1 || \
        warn "could not enable unattended-upgrades.service (check 'systemctl status unattended-upgrades')"
    fi
    log "         Security origins are governed by /etc/apt/apt.conf.d/50unattended-upgrades (Ubuntu default: -security only)."
  else
    log "Step 2/5 [dry-run] unattended-upgrades installed=${UU_INSTALLED}"
    if [[ "${CURRENT_AUTO}"$'\n' == "$AUTO_UPGRADES_CONTENT" ]]; then
      log "         ${AUTO_UPGRADES_FILE} already configured."
    else
      log "         would install unattended-upgrades (if missing), write ${AUTO_UPGRADES_FILE}:"
      printf '%s' "$AUTO_UPGRADES_CONTENT" | sed 's/^/           /'
      log "         and run: systemctl enable --now unattended-upgrades"
    fi
  fi
fi

# ---------------------------------------------------------------------------
# 3. Reboot required?
# ---------------------------------------------------------------------------
if [[ -f /var/run/reboot-required ]]; then
  warn "Step 3/5 REBOOT REQUIRED (/var/run/reboot-required present)."
  if [[ -r /var/run/reboot-required.pkgs ]]; then
    sed 's/^/           pkg: /' /var/run/reboot-required.pkgs | sort -u | head -n 20 >&2 || true
  fi
  warn "         Schedule a maintenance reboot (Foundry Guard restarts via systemd/Docker restart policy)."
else
  log "Step 3/5 No reboot required."
fi

# ---------------------------------------------------------------------------
# 4. Listening ports
# ---------------------------------------------------------------------------
log "Step 4/5 Listening TCP sockets (ss -tlnp):"
SS_OUT=""
if command -v ss >/dev/null 2>&1; then
  # Process names need root; fall back to unprivileged output if sudo is unavailable/declined.
  SS_OUT="$(as_root_ro ss -tlnp 2>/dev/null || ss -tlnp 2>/dev/null || true)"
  printf '%s\n' "$SS_OUT" | sed 's/^/           /'
  PUBLIC_FG="$(printf '%s\n' "$SS_OUT" | awk 'NR>1 && $4 ~ /^(0\.0\.0\.0|\[::\]|\*|::):(8787|18787)$/ {print $4}' | sort -u || true)"
  if [[ -n "$PUBLIC_FG" ]]; then
    while IFS= read -r sock; do
      warn "Foundry Guard port bound on ALL interfaces: ${sock}"
    done <<< "$PUBLIC_FG"
    warn "Restrict inbound 8787/18787 with an Azure NSG rule (deny from Internet; allow only trusted source IPs /"
    warn "Cloudflare Tunnel runs outbound and needs NO inbound rule). Or bind FG_BIND_HOST=127.0.0.1."
  else
    log "         8787/18787 are not bound to 0.0.0.0/[::] (good)."
  fi
else
  warn "ss not found (install iproute2) — cannot report listening ports."
fi

# ---------------------------------------------------------------------------
# 5. ufw status (report only; never enabled here)
# ---------------------------------------------------------------------------
if command -v ufw >/dev/null 2>&1; then
  log "Step 5/5 ufw status (report only — this script never enables ufw):"
  as_root_ro ufw status verbose 2>/dev/null | sed 's/^/           /' || warn "could not read ufw status (needs root)."
else
  log "Step 5/5 ufw not installed (fine: rely on Azure NSG)."
fi

if [[ "$APPLY" == "true" ]]; then
  log "Done (applied)."
else
  log "Done (dry-run). Re-run with --yes to apply package updates and unattended-upgrades."
fi
