# SENTINEL — Linux System Observatory

A zero-dependency, self-hosted Linux monitoring, terminal, Docker, observability, security, and infrastructure web interface built in pure Python 3 (`asyncio` + stdlib) and vanilla HTML/CSS/JS — styled in a dark obsidian theme with electric pink and cyan-blue accents, optimized for both desktop and mobile.

## Modules

### Core
1. **System Monitor (`/`)** — Real-time CPU utilization (per-core heatmap + stacked user/sys/iowait breakdown), Memory & Swap, 60-sample glowing Canvas waveforms (CPU/RAM + Network/Disk I/O), thermal sensors, mounted filesystems, network interfaces, and live normalized (`0–100%`) process explorer.
2. **Linux Terminal (`/terminal`)** — Interactive Linux PTY shell over native RFC 6455 WebSockets (`/ws/terminal`) with built-in ANSI/VT100 rendering, resize support, quick-run diagnostic chips, direct container shell attach (`docker exec -it`), and HTTP fallback.
3. **Docker Fleet (`/docker`)** — Fast parallel Docker Unix-socket manager with background stats caching, live ticking lifetimes, Container ID copy, CPU/RAM metrics, ports/networks/health badges, Start/Stop/Restart/Pause/Remove actions, live Logs modal, Inspect modal, and Cards/Table views.

### Observability
4. **Logs Visualizer (`/logs`)** — Unified Systemd Journal (`journalctl`), `/var/log` files, and Docker container log viewer with a live stacked severity histogram, highlighted search, auto-tail, and `.log` export.
5. **Service Uptime (`/uptime`)** — HTTP/HTTPS availability probes with 45-bar visual heartbeat strips, response-time stats, HTTPS TLS certificate expiry countdown, and outage/interruption history.
6. **Alert Center & Free Phone Push (`/alerts`)** — Configurable threshold rules (CPU, RAM, Disk, Thermals, Load, Uptime, TLS, Docker, Backups) with 100% free phone push notifications via **ntfy**, **Telegram Bot**, or **Discord/Webhook**.
7. **Security Watch (`/security`)** — Automated Security Posture Score (0–100), SSH hardening checks, deduplicated Listening Ports with Docker container owners & LAN/VPN/LOCAL tags, 24h SSH brute-force tracking, UFW/Fail2ban status, and Sentinel auth audit log.

### Infrastructure
8. **Update Manager (`/updates`)** — Core software versions, pending APT & security patches with per-package **Update** & **Upgrade All** buttons, searchable installed packages (`dpkg-query`), local Docker images, and update logs.
9. **Hardware Inventory (`/hardware`)** — CPU architecture/caches/flags, Motherboard & BIOS (`/sys/class/dmi/id`), RAM, physical storage drives (`lsblk`), and PCI/USB devices.
10. **Network Map (`/network`)** — Interactive radial **Cluster View** Canvas graph mapping the host hub, gateway, VPN, Docker networks, containers, published ports, and LAN ARP neighbors (drag, pan, zoom, inspect).
11. **Connection History (`/connections`)** — Unified SSH/Linux login history (`last`), Sentinel web auth audit, Apache access logs, and live established TCP peers.
12. **Backup Monitor (`/backups`)** — Tracks local archive folders and `rclone` cloud remotes (freshness, retention, storage size, schedules) with stale-backup alerting.
13. **Power & Cost (`/power`)** — Live electricity draw (Intel RAPL or calibrated wall-power model), real-history-first Day/Week/Month/Year cost calculator (with Dual Tariff HP/HC support), hourly/daily Watts & Cost evolution charts, and an interactive What-If simulator.

### Authentication
- Built-in dark pink-and-blue **Login Page (`/login`)** with PBKDF2-HMAC-SHA256 password hashing (310,000 iterations), `HttpOnly`/`SameSite=Lax`/`Secure` session cookies, brute-force IP rate limiting, first-run admin setup, and CLI account management (`python3 sentinel_auth.py set-user <user>`).

## Quick Start

Requires only **Python 3.10+** (zero third-party packages):

```bash
git clone https://github.com/AzuuuKo/Sentinel.git sentinel
cd sentinel
python3 run.py --host 127.0.0.1 --port 8095
```

Open `http://127.0.0.1:8095` to create your initial admin account.

## Production Deployment (systemd + Apache2 + Cloudflare Tunnel)

```bash
# Install systemd service + Apache2 reverse proxy (HTTP + WebSocket)
sudo SENTINEL_DOMAIN=sentinel.example.com /opt/Sentinel/deploy/install.sh

# Optional: Enable scoped 1-click APT updates from Update Manager
sudo /opt/Sentinel/deploy/enable-apt-updates.sh

# Optional: Install & configure UFW + Fail2ban
sudo /opt/Sentinel/deploy/setup-security.sh
```
