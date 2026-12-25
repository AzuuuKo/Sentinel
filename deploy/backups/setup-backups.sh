#!/usr/bin/env bash
# Root setup script for backups & Sentinel backup monitoring:
# 1. Fixes ownership/permissions on /home/ob1/.config/rclone/rclone.conf (ob1:ob1 0600)
#    so both root backups and Sentinel (user ob1) can read & refresh OAuth tokens.
# 2. Installs improved /usr/local/bin/backup-vaultwarden.sh (SQLite-safe + scoped prune)
#    and /usr/local/bin/backup-server-configs.sh (off-site encrypted configs backup).
# 3. Schedules /etc/cron.d/server-configs-backup (Wed & Sun at 04:15) so Sentinel also
#    auto-discovers the schedule.
# 4. Runs an initial server-configs backup and restarts sentinel.service.

set -euo pipefail

if [[ "${EUID}" -ne 0 ]]; then
  echo "Please run as root: sudo $0" >&2
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RCLONE_CONF="/home/ob1/.config/rclone/rclone.conf"

echo "==> 1/5 Permissions rclone.conf (ob1:ob1, 0600)..."
if [[ -f "$RCLONE_CONF" ]]; then
  chown ob1:ob1 "$RCLONE_CONF"
  chmod 600 "$RCLONE_CONF"
  ls -la "$RCLONE_CONF"
else
  echo "WARNING: $RCLONE_CONF not found!" >&2
fi

echo "==> 2/5 Installation des scripts dans /usr/local/bin/..."
install -m 0755 -o root -g root "${SCRIPT_DIR}/backup-vaultwarden.sh" /usr/local/bin/backup-vaultwarden.sh
install -m 0755 -o root -g root "${SCRIPT_DIR}/backup-server-configs.sh" /usr/local/bin/backup-server-configs.sh

echo "==> 3/5 Programmation cron (/etc/cron.d/server-configs-backup)..."
cat >/etc/cron.d/server-configs-backup <<'EOF'
# Encrypted off-site backup of server & Docker configs to Google Drive (Wed & Sun at 04:15)
SHELL=/bin/bash
PATH=/usr/local/sbin:/usr/local/bin:/sbin:/bin:/usr/sbin:/usr/bin
15 4 * * 0,3 root /usr/local/bin/backup-server-configs.sh >> /var/log/server-configs-backup.log 2>&1
EOF
chmod 0644 /etc/cron.d/server-configs-backup
touch /var/log/server-configs-backup.log
chmod 0644 /var/log/server-configs-backup.log

echo "==> 4/5 Test accès rclone en tant que ob1 + premier backup server-configs..."
su -s /bin/bash ob1 -c "rclone --config '${RCLONE_CONF}' lsjson --files-only gdrive-crypt: | head -n 5"
/usr/local/bin/backup-server-configs.sh | tee -a /var/log/server-configs-backup.log

echo "==> 5/5 Redémarrage de sentinel.service..."
systemctl restart sentinel.service
systemctl is-active sentinel.service

echo ""
echo "Terminé ! Pense à sauvegarder une copie hors-ligne de ${RCLONE_CONF} (ex. dans Vaultwarden + support local)."
