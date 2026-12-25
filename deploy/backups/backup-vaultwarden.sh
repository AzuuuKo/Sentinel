#!/usr/bin/env bash
# Backup Vaultwarden data (SQLite-safe) to encrypted Google Drive via rclone.
# Preserves rclone.conf ownership for user ob1 so Sentinel can monitor backups.

set -euo pipefail

SOURCE="/opt/vaultwarden/data"
RCLONE_CONFIG="/home/ob1/.config/rclone/rclone.conf"
RCLONE_OWNER="ob1:ob1"
REMOTE="gdrive-crypt:"
RETENTION_DAYS="14d"

DATE="$(date +%Y-%m-%d_%H-%M-%S)"
ARCHIVE="vaultwarden-${DATE}.tar.gz"
WORKDIR="$(mktemp -d /tmp/vaultwarden-backup.XXXXXX)"
STAGE="${WORKDIR}/data"

cleanup() {
  rm -rf "$WORKDIR"
  if [[ -f "$RCLONE_CONFIG" && "${EUID}" -eq 0 ]]; then
    chown "$RCLONE_OWNER" "$RCLONE_CONFIG" 2>/dev/null || true
    chmod 600 "$RCLONE_CONFIG" 2>/dev/null || true
  fi
}
trap cleanup EXIT

mkdir -p "$STAGE"

echo "[$(date)] Création du backup Vaultwarden (snapshot SQLite cohérent)..."

# Copy non-SQLite files first (rsa_key.pem, attachments, sends, icon_cache, etc.)
tar -C "$SOURCE" \
  --exclude='./db.sqlite3' \
  --exclude='./db.sqlite3-wal' \
  --exclude='./db.sqlite3-shm' \
  --exclude='./tmp' \
  -cf - . | tar -C "$STAGE" -xf -

# Consistent online SQLite backup
if [[ -f "${SOURCE}/db.sqlite3" ]]; then
  if command -v sqlite3 >/dev/null 2>&1; then
    sqlite3 "${SOURCE}/db.sqlite3" ".backup '${STAGE}/db.sqlite3'"
  else
    cp -a "${SOURCE}/db.sqlite3" "${STAGE}/db.sqlite3"
  fi
fi

tar -czf "${WORKDIR}/${ARCHIVE}" -C "$STAGE" .
SIZE_H="$(du -h "${WORKDIR}/${ARCHIVE}" | cut -f1)"
echo "[$(date)] Archive créée : ${ARCHIVE} (${SIZE_H})"

echo "[$(date)] Upload vers Google Drive (${REMOTE})..."
rclone --config "$RCLONE_CONFIG" copy "${WORKDIR}/${ARCHIVE}" "$REMOTE"

echo "[$(date)] Suppression des anciens backups Vaultwarden (> ${RETENTION_DAYS})..."
rclone --config "$RCLONE_CONFIG" delete "$REMOTE" \
  --max-depth 1 \
  --include "vaultwarden-*.tar.gz" \
  --min-age "$RETENTION_DAYS"

echo "[$(date)] Backup Vaultwarden terminé."
