#!/usr/bin/env bash
set -euo pipefail

if [[ "${EUID}" -ne 0 ]]; then
  echo "Please run as root: sudo $0" >&2
  exit 1
fi

echo "==> [1/4] Installing UFW, Fail2ban, and python3-systemd..."
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y ufw fail2ban python3-systemd

echo "==> [2/4] Configuring UFW firewall rules (lockout-safe)..."
ufw default deny incoming
ufw default allow outgoing

# Keep SSH, Tailscale VPN, LAN, and Docker->Apache2 (Cloudflare Tunnel) working
ufw allow 22/tcp comment 'SSH'
ufw allow in on tailscale0 comment 'Tailscale VPN'
ufw allow 41641/udp comment 'Tailscale WireGuard'
ufw allow from 192.168.1.0/24 to any port 80 proto tcp comment 'Apache2 LAN'
ufw allow from 172.16.0.0/12 to any port 80 proto tcp comment 'Cloudflared Docker -> Apache2'
ufw allow from 192.168.1.0/24 to any port 53 comment 'AdGuard DNS LAN'

ufw --force enable
systemctl enable ufw

echo "==> [3/4] Configuring Fail2ban (SSH + UFW banaction + systemd journal)..."
cat >/etc/fail2ban/jail.local <<'EOF'
[DEFAULT]
# Never lock out localhost or Tailscale VPN recovery access
ignoreip = 127.0.0.1/8 ::1 100.64.0.0/10
bantime = 1h
findtime = 10m
maxretry = 5
banaction = ufw

[sshd]
enabled = true
port = ssh
backend = systemd
EOF

systemctl enable --now fail2ban
systemctl restart fail2ban

echo "==> [4/4] Restarting sentinel.service & verifying..."
systemctl restart sentinel.service || true
sleep 1

echo ""
echo "--- UFW Status ---"
ufw status verbose
echo ""
echo "--- Fail2ban sshd Jail ---"
fail2ban-client status sshd
echo ""
echo "Done! Both UFW and Fail2ban are active and integrated with Sentinel Security Watch."
