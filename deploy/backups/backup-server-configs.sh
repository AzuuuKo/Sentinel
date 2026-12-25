#!/usr/bin/env bash
# Backup critical server & Docker application configs (excluding large media/caches)
# to encrypted Google Drive (gdrive-crypt:server-configs/) via rclone.
#
# Usage:
#   backup-server-configs.sh              # full backup + upload + retention prune
#   backup-server-configs.sh --dry-run    # build archive locally, print size & contents summary, do not upload

set -euo pipefail

DRY_RUN=0
if [[ "${1:-}" == "--dry-run" ]]; then
  DRY_RUN=1
fi

RCLONE_CONFIG="/home/ob1/.config/rclone/rclone.conf"
RCLONE_OWNER="ob1:ob1"
REMOTE="gdrive-crypt:server-configs"
RETENTION_DAYS="30d"

DATE="$(date +%Y-%m-%d_%H-%M-%S)"
ARCHIVE="server-configs-${DATE}.tar.gz"
WORKDIR="$(mktemp -d /tmp/server-configs-backup.XXXXXX)"
STAGE="${WORKDIR}/snapshot"

cleanup() {
  rm -rf "$WORKDIR"
  if [[ -f "$RCLONE_CONFIG" && "${EUID}" -eq 0 ]]; then
    chown "$RCLONE_OWNER" "$RCLONE_CONFIG" 2>/dev/null || true
    chmod 600 "$RCLONE_CONFIG" 2>/dev/null || true
  fi
}
trap cleanup EXIT

mkdir -p "$STAGE/opt" "$STAGE/docker-appdata" "$STAGE/etc" "$STAGE/crontabs" "$STAGE/usr-local-bin"

copy_if_exists() {
  local src="$1"
  local dst="$2"
  shift 2
  if [[ -e "$src" ]]; then
    mkdir -p "$dst"
    tar -C "$(dirname "$src")" "$@" -cf - "$(basename "$src")" 2>/dev/null | tar -C "$dst" -xf - 2>/dev/null || true
  fi
}

sqlite_snap() {
  local db="$1"
  local out="$2"
  if [[ -f "$db" && -r "$db" ]]; then
    mkdir -p "$(dirname "$out")"
    if command -v sqlite3 >/dev/null 2>&1; then
      sqlite3 "$db" ".backup '${out}'" 2>/dev/null || cp -a "$db" "$out" 2>/dev/null || true
    else
      cp -a "$db" "$out" 2>/dev/null || true
    fi
  fi
}

echo "[$(date)] Création du backup des configurations serveur..."

# 1. /opt services & scripts (excluding heavy media, git objects, caches, logs)
for d in Sentinel cloudflared vpn stirling adguard Caddyfile scripts doc-gest website website-azuuuko; do
  copy_if_exists "/opt/${d}" "$STAGE/opt" \
    --exclude='.git' \
    --exclude='__pycache__' \
    --exclude='*.pyc' \
    --exclude='*.log' \
    --exclude='logs'
done

# Vaultwarden compose file (data is backed up daily by backup-vaultwarden.sh)
copy_if_exists "/opt/vaultwarden/docker-compose.yml" "$STAGE/opt/vaultwarden"

# Streaming compose & scripts (excluding 3.3T media & old pre-migration stackARR)
copy_if_exists "/opt/streaming/docker-compose.yml" "$STAGE/opt/streaming"
copy_if_exists "/opt/streaming/scripts" "$STAGE/opt/streaming" \
  --exclude='__pycache__' \
  --exclude='*.pyc' \
  --exclude='*.log'

# Pi-hole configs & clean gravity.db snapshot (excluding bulky FTL query DB & caches)
if [[ -d /opt/pihole ]]; then
  copy_if_exists "/opt/pihole" "$STAGE/opt" \
    --exclude='pihole-FTL.db*' \
    --exclude='gravity.db' \
    --exclude='gravity_old.db' \
    --exclude='listsCache' \
    --exclude='*.log'
  sqlite_snap "/opt/pihole/etc-pihole/gravity.db" "$STAGE/opt/pihole/etc-pihole/gravity.db"
fi

# 2. /docker/appdata critical configs
# *arr apps: grab their latest scheduled backup zip (clean DB + config) + config.xml
for app in sonarr radarr prowlarr chaptarr; do
  app_dir="/docker/appdata/${app}"
  if [[ -d "$app_dir" ]]; then
    mkdir -p "$STAGE/docker-appdata/${app}"
    [[ -f "${app_dir}/config.xml" ]] && cp -a "${app_dir}/config.xml" "$STAGE/docker-appdata/${app}/" 2>/dev/null || true
    latest_zip="$(ls -1t "${app_dir}/Backups/scheduled/"*.zip 2>/dev/null | head -n 1 || true)"
    if [[ -n "$latest_zip" ]]; then
      cp -a "$latest_zip" "$STAGE/docker-appdata/${app}/"
    fi
  fi
done

# Jellyfin: XML configs, users, scheduled tasks, IPTV, plugins configs + clean DB dump
# (excludes 4G metadata, 440M cache, 468M subtitles, transcodes, logs)
if [[ -d /docker/appdata/jellyfin ]]; then
  mkdir -p "$STAGE/docker-appdata/jellyfin/data"
  for item in branding.xml database.xml encoding.xml livetv.xml logging.default.json metadata.xml network.xml system.xml users ScheduledTasks iptv; do
    copy_if_exists "/docker/appdata/jellyfin/${item}" "$STAGE/docker-appdata/jellyfin"
  done
  copy_if_exists "/docker/appdata/jellyfin/data/root" "$STAGE/docker-appdata/jellyfin/data"
  copy_if_exists "/docker/appdata/jellyfin/data/plugins/configurations" "$STAGE/docker-appdata/jellyfin/data/plugins"
  sqlite_snap "/docker/appdata/jellyfin/data/data/jellyfin.db" "$STAGE/docker-appdata/jellyfin/data/jellyfin.db"
  sqlite_snap "/docker/appdata/jellyfin/data/data/playback_reporting.db" "$STAGE/docker-appdata/jellyfin/data/playback_reporting.db"
fi

# Other lightweight appdata configs
for app in seerr cwa shelfmark libreseerr bookkeep; do
  copy_if_exists "/docker/appdata/${app}" "$STAGE/docker-appdata" \
    --exclude='cache' \
    --exclude='Cache' \
    --exclude='logs' \
    --exclude='*.log'
done

copy_if_exists "/docker/appdata/posterizarr/config" "$STAGE/docker-appdata/posterizarr" \
  --exclude='*.log' \
  --exclude='Logs'
copy_if_exists "/docker/appdata/qbittorrent" "$STAGE/docker-appdata" \
  --exclude='logs' \
  --exclude='*.log' \
  --exclude='BT_backup'
copy_if_exists "/docker/appdata/cross-seed" "$STAGE/docker-appdata" \
  --exclude='torrent_cache' \
  --exclude='logs' \
  --exclude='*.log'

# 3. System configs & custom scripts
for etc_item in apache2 systemd/system cron.d crontab fstab sudoers.d hosts fail2ban ufw ssh/sshd_config ssh/sshd_config.d; do
  if [[ -e "/etc/${etc_item}" ]]; then
    parent_rel="$(dirname "$etc_item")"
    mkdir -p "$STAGE/etc/${parent_rel}"
    cp -a "/etc/${etc_item}" "$STAGE/etc/${parent_rel}/" 2>/dev/null || true
  fi
done

copy_if_exists "/usr/local/bin" "$STAGE/usr-local-bin"

# Crontabs
crontab -l > "$STAGE/crontabs/current_user.crontab" 2>/dev/null || true
if [[ "${EUID}" -eq 0 ]]; then
  crontab -u root -l > "$STAGE/crontabs/root.crontab" 2>/dev/null || true
  crontab -u ob1 -l > "$STAGE/crontabs/ob1.crontab" 2>/dev/null || true
fi

# 4. Build archive
tar -czf "${WORKDIR}/${ARCHIVE}" -C "$STAGE" .
SIZE_H="$(du -h "${WORKDIR}/${ARCHIVE}" | cut -f1)"
echo "[$(date)] Archive créée : ${ARCHIVE} (${SIZE_H})"

if [[ "$DRY_RUN" -eq 1 ]]; then
  echo "[$(date)] Mode --dry-run : répartition par dossier dans le snapshot :"
  du -sh "$STAGE"/* "$STAGE/opt"/* "$STAGE/docker-appdata"/* 2>/dev/null | sort -hr | head -n 25
  echo "[$(date)] Dry-run terminé (aucun upload effectué)."
  exit 0
fi

echo "[$(date)] Upload vers Google Drive (${REMOTE})..."
rclone --config "$RCLONE_CONFIG" copy "${WORKDIR}/${ARCHIVE}" "$REMOTE"

echo "[$(date)] Suppression des anciens backups configs (> ${RETENTION_DAYS})..."
rclone --config "$RCLONE_CONFIG" delete "$REMOTE" \
  --max-depth 1 \
  --include "server-configs-*.tar.gz" \
  --min-age "$RETENTION_DAYS"

echo "[$(date)] Backup configurations terminé."
