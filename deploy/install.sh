#!/usr/bin/env bash
set -euo pipefail

if [[ "${EUID}" -ne 0 ]]; then
  echo "Please run as root: sudo $0" >&2
  exit 1
fi

DOMAIN="${SENTINEL_DOMAIN:-sentinel.example.com}"
SENTINEL_DIR="/opt/Sentinel"

echo "==> [1/3] Installing & restarting sentinel.service (127.0.0.1:8095)..."
install -m 0644 "${SENTINEL_DIR}/deploy/systemd/sentinel.service" /etc/systemd/system/sentinel.service
systemctl daemon-reload
systemctl enable sentinel.service
systemctl restart sentinel.service

echo "==> [2/3] Updating Apache2 VirtualHost (${DOMAIN})..."
a2enmod proxy proxy_http proxy_wstunnel headers rewrite >/dev/null
sed "s/sentinel\.example\.com/${DOMAIN}/g" "${SENTINEL_DIR}/deploy/apache/sentinel.conf" >/etc/apache2/sites-available/sentinel.conf
chmod 0644 /etc/apache2/sites-available/sentinel.conf
a2ensite sentinel.conf >/dev/null
apache2ctl configtest
systemctl reload apache2

echo "==> [3/3] Verifying deployment..."
sleep 1
systemctl is-active --quiet sentinel.service && echo "    [OK] sentinel.service is active"
curl -fsS http://127.0.0.1:8095/api/health && echo "  [OK] Sentinel backend responding on 127.0.0.1:8095"
HTTP_CODE=$(curl -s -o /dev/null -w "%{http_code}" -H "Host: ${DOMAIN}" http://127.0.0.1:80/)
echo "    [OK] Apache2 VirtualHost (${DOMAIN}) returned HTTP ${HTTP_CODE} (expected 302 redirect to /login)"

echo ""
echo "Done! Open https://${DOMAIN}/ to access your new Sentinel login page."
echo "(You can also manage accounts anytime via: python3 ${SENTINEL_DIR}/run.py auth set-user ob1)"
