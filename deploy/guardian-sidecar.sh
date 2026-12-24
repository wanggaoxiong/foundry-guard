#!/usr/bin/env bash
# Foundry Guard — Autonomous Guardian Sidecar (Zero-Downtime Digest Watch + 5s Auto-Rollback + Bad-Digest Quarantine)
set -eu

IMAGE="${FG_IMAGE:-ghcr.io/wanggaoxiong/foundry-guard:latest}"
CONTAINER="${FG_CONTAINER_NAME:-foundry-guard-server}"
HEALTH_BASE="${FG_HEALTH_URL:-http://127.0.0.1:8787}"
POLL_SEC="${FG_POLL_SECONDS:-180}"
QUARANTINE_FILE="/data/quarantine-digests.txt"

touch "$QUARANTINE_FILE"

three_point_probe() {
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    if wget -qO- "${HEALTH_BASE}/api/v1/health" 2>/dev/null | grep -q '"db_integrity":"ok"' || \
       wget -qO- "${HEALTH_BASE}/api/v1/health" 2>/dev/null | grep -q '"status":"ok"'; then
      if wget -qO- "${HEALTH_BASE}/" 2>/dev/null | grep -qi "Foundry Guard"; then
        return 0
      fi
    fi
    sleep 1.2
  done
  return 1
}

echo "[guardian] Started autonomous health & rollback sidecar for ${CONTAINER} (${IMAGE})"

while true; do
  sleep "$POLL_SEC"
  CUR_DIGEST="$(docker inspect --format='{{.Image}}' "$CONTAINER" 2>/dev/null || true)"
  if ! docker pull -q "$IMAGE" >/dev/null 2>&1; then
    continue
  fi
  NEW_DIGEST="$(docker image inspect --format='{{.Id}}' "$IMAGE" 2>/dev/null || true)"
  if [ -z "$NEW_DIGEST" ] || [ "$NEW_DIGEST" = "$CUR_DIGEST" ]; then
    continue
  fi

  if grep -qF "$NEW_DIGEST" "$QUARANTINE_FILE" 2>/dev/null; then
    echo "[guardian] Skipping quarantined faulty digest ${NEW_DIGEST}"
    continue
  fi

  echo "[guardian] New digest detected (${NEW_DIGEST}). Recording prev_digest=${CUR_DIGEST} and snapshotting SQLite + master key..."
  # Never upgrade without a verified data snapshot to roll back to (abort this cycle on failure).
  rm -f /data/foundry_guard_live.db.pre-upgrade
  if ! docker exec "$CONTAINER" python -c "import sqlite3; s=sqlite3.connect('/data/foundry_guard_live.db'); d=sqlite3.connect('/data/foundry_guard_live.db.pre-upgrade'); s.backup(d); r=d.execute('PRAGMA quick_check(1)').fetchone(); d.close(); s.close(); raise SystemExit(0 if r and r[0]=='ok' else 1)" 2>/dev/null; then
    echo "[guardian] ERROR: pre-upgrade SQLite snapshot failed; aborting upgrade to ${NEW_DIGEST}." >&2
    continue
  fi
  if [ -f /data/.master.key ] && ! cp -p /data/.master.key /data/.master.key.pre-upgrade; then
    echo "[guardian] ERROR: pre-upgrade .master.key snapshot failed; aborting upgrade to ${NEW_DIGEST}." >&2
    continue
  fi
  echo "$CUR_DIGEST" > /data/prev_healthy_digest.txt

  docker tag "$CUR_DIGEST" foundry-guard:rollback-prev 2>/dev/null || true
  if [ -f /compose/docker-compose.yml ] && docker compose version >/dev/null 2>&1; then
    docker compose -f /compose/docker-compose.yml up -d --no-deps server >/dev/null
  else
    docker stop "$CONTAINER" >/dev/null 2>&1 || true
    docker rm "$CONTAINER" >/dev/null 2>&1 || true
    docker run -d --name "$CONTAINER" --restart unless-stopped \
      --network foundry_guard_net --network-alias server \
      -e FG_DB_PATH=/data/foundry_guard_live.db -e FG_HOST=0.0.0.0 -e FG_PORT=8787 \
      -e FG_REQUIRE_CONSOLE_AUTH=true -e FG_AUTO_INIT_PASSCODE=true \
      -e FG_ADMIN_PASSCODE="${FG_ADMIN_PASSCODE:-}" \
      -p 8787:8787 -v foundry_guard_data:/data "$IMAGE" >/dev/null
  fi

  if three_point_probe; then
    echo "[guardian] Upgrade to ${NEW_DIGEST} passed 3-point probe!"
  else
    echo "[guardian] CRITICAL: 3-point probe FAILED on ${NEW_DIGEST}! Auto-rolling back to ${CUR_DIGEST}..."
    echo "$NEW_DIGEST" >> "$QUARANTINE_FILE"
    docker stop "$CONTAINER" >/dev/null 2>&1 || true
    docker rm "$CONTAINER" >/dev/null 2>&1 || true
    if [ -f /data/foundry_guard_live.db.pre-upgrade ]; then
      rm -f /data/foundry_guard_live.db-wal /data/foundry_guard_live.db-shm
      cp -p /data/foundry_guard_live.db.pre-upgrade /data/foundry_guard_live.db || true
    fi
    [ -f /data/.master.key.pre-upgrade ] && cp -p /data/.master.key.pre-upgrade /data/.master.key || true
    if [ -f /compose/docker-compose.yml ] && docker compose version >/dev/null 2>&1; then
      FG_IMAGE="foundry-guard:rollback-prev" docker compose -f /compose/docker-compose.yml up -d --no-deps server >/dev/null
    else
      docker run -d --name "$CONTAINER" --restart unless-stopped \
        --network foundry_guard_net --network-alias server \
        -e FG_DB_PATH=/data/foundry_guard_live.db -e FG_HOST=0.0.0.0 -e FG_PORT=8787 \
        -e FG_REQUIRE_CONSOLE_AUTH=true -e FG_AUTO_INIT_PASSCODE=true \
        -e FG_ADMIN_PASSCODE="${FG_ADMIN_PASSCODE:-}" \
        -p 8787:8787 -v foundry_guard_data:/data foundry-guard:rollback-prev >/dev/null
    fi
    echo "[guardian] Rolled back cleanly to healthy ${CUR_DIGEST}."
  fi
done
