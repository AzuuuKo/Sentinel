#!/usr/bin/env bash
set -euo pipefail

if [[ "${EUID}" -ne 0 ]]; then
  echo "Please run as root: sudo $0" >&2
  exit 1
fi

SUDOERS_FILE="/etc/sudoers.d/sentinel-apt"
TMP_FILE="$(mktemp)"
trap 'rm -f "$TMP_FILE"' EXIT

cat >"$TMP_FILE" <<'EOF'
# Allow Sentinel (user ob1) to run non-interactive APT upgrades only
Defaults:ob1 !requiretty
ob1 ALL=(root) NOPASSWD: /usr/bin/apt-get update, /usr/bin/apt-get upgrade -y, /usr/bin/apt-get install -y --only-upgrade -- *
EOF

chmod 0440 "$TMP_FILE"
visudo -cf "$TMP_FILE"
install -m 0440 -o root -g root "$TMP_FILE" "$SUDOERS_FILE"

systemctl restart sentinel.service || true
echo "Enabled 1-click APT package updates in Sentinel (${SUDOERS_FILE})."
