#!/usr/bin/env bash
# Denní automatický update z origin/main.
#   - když je na mainu novější commit: záloha → nasazení → kontrola zdraví → při chybě návrat
#   - spouští ho systemd timer (deploy/klikuj-update.timer), ručně: scripts/auto-update.sh [--force]
set -euo pipefail

APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
BRANCH="${KLIKUJ_BRANCH:-main}"
CONTAINER="klikuj"
KEEP_BACKUPS=14
HEALTH_TIMEOUT=180

cd "$APP_DIR"
exec 9>"$APP_DIR/.auto-update.lock"
if command -v flock >/dev/null; then
  flock -n 9 || { echo "Update už běží, končím."; exit 0; }
else
  echo "Varování: flock není k dispozici, souběžné spuštění se nehlídá."
fi

DOCKER=(docker)
docker info >/dev/null 2>&1 || DOCKER=(sudo -n docker)  # bez práv k socketu přes sudo
compose() { "${DOCKER[@]}" compose "$@"; }
log() { echo "[$(date '+%F %T')] $*"; }

git fetch --quiet origin "$BRANCH"
LOCAL="$(git rev-parse HEAD)"
REMOTE="$(git rev-parse "origin/$BRANCH")"

if [ "$LOCAL" = "$REMOTE" ] && [ "${1:-}" != "--force" ]; then
  log "Aktuální verze ${LOCAL:0:7}, nic k aktualizaci."
  exit 0
fi

if ! git diff --quiet || ! git diff --cached --quiet; then
  log "CHYBA: na serveru jsou lokální úpravy sledovaných souborů – update přerušen (git status)."
  exit 1
fi

log "Nová verze: ${LOCAL:0:7} → ${REMOTE:0:7}"
git --no-pager log --oneline "$LOCAL..$REMOTE" | sed 's/^/  /' || true

# --- záloha databáze a klíčů ---
STAMP="$(date +%F_%H%M%S)"
BACKUP_DIR="$APP_DIR/backups/$STAMP"
if [ "$("${DOCKER[@]}" inspect -f '{{.State.Running}}' "$CONTAINER" 2>/dev/null)" = "true" ]; then
  mkdir -p "$BACKUP_DIR"
  chmod 700 "$APP_DIR/backups"
  compose exec -T "$CONTAINER" python -c \
    "import sqlite3; s=sqlite3.connect('/data/klikuj.db'); d=sqlite3.connect('/data/backup.db'); s.backup(d); d.close()"
  # přes cat → soubory patří uživateli, ne rootovi (docker běží přes sudo)
  ( umask 077
    compose exec -T "$CONTAINER" cat /data/backup.db > "$BACKUP_DIR/klikuj.db"
    compose exec -T "$CONTAINER" cat /data/vapid_private.pem > "$BACKUP_DIR/vapid_private.pem"
    compose exec -T "$CONTAINER" cat /data/secret.key > "$BACKUP_DIR/secret.key" )
  compose exec -T "$CONTAINER" rm -f /data/backup.db
  [ -s "$BACKUP_DIR/klikuj.db" ] || { log "CHYBA: záloha je prázdná – update přerušen."; exit 1; }
  log "Záloha: $BACKUP_DIR"
else
  log "Kontejner neběží – záloha přeskočena."
fi
ls -1d "$APP_DIR"/backups/*/ 2>/dev/null | sort -r | tail -n +"$((KEEP_BACKUPS + 1))" | while read -r d; do rm -rf "$d"; done

# --- nasazení ---
"${DOCKER[@]}" image inspect klikuj:latest >/dev/null 2>&1 && "${DOCKER[@]}" tag klikuj:latest klikuj:prev
git reset --hard --quiet "$REMOTE"
chmod +x "$APP_DIR/scripts/auto-update.sh"

wait_healthy() {
  local deadline=$((SECONDS + HEALTH_TIMEOUT)) status
  while [ $SECONDS -lt $deadline ]; do
    status="$("${DOCKER[@]}" inspect -f '{{.State.Health.Status}}' "$CONTAINER" 2>/dev/null || echo missing)"
    [ "$status" = "healthy" ] && return 0
    [ "$status" = "unhealthy" ] && return 1
    sleep 5
  done
  return 1
}

if compose up -d --build && wait_healthy; then
  log "Hotovo, běží ${REMOTE:0:7}."
  "${DOCKER[@]}" image prune -f >/dev/null || true
  exit 0
fi

# --- návrat na předchozí verzi ---
log "CHYBA: nová verze nenaběhla, vracím ${LOCAL:0:7}."
compose logs --tail 50 "$CONTAINER" || true
git reset --hard --quiet "$LOCAL"
if "${DOCKER[@]}" image inspect klikuj:prev >/dev/null 2>&1; then
  "${DOCKER[@]}" tag klikuj:prev klikuj:latest
  compose up -d --no-build
else
  compose up -d --build
fi
if wait_healthy; then
  log "Návrat OK, běží ${LOCAL:0:7}. Databáze se automaticky neobnovuje – záloha je v $BACKUP_DIR."
else
  log "KRITICKÉ: ani předchozí verze nenaběhla. Zkontroluj ručně: docker compose logs $CONTAINER"
fi
exit 1
