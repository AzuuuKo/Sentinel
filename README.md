<div align="center">

# ⬡ SENTINEL

### **All-in-One Linux System Observatory, Web Terminal & Docker Fleet Manager**

*Zero third-party dependencies • Pure Python 3 `asyncio` • Dark Obsidian Pink & Cyan-Blue UI • Desktop & Mobile Ready*

<p>
  <img src="https://img.shields.io/badge/Python-3.10%2B-00d4ff?style=for-the-badge&logo=python&logoColor=060712" alt="Python 3.10+" />
  <img src="https://img.shields.io/badge/Dependencies-Zero-ff2e97?style=for-the-badge" alt="Zero Dependencies" />
  <img src="https://img.shields.io/badge/Docker-Unix%20Socket-00d4ff?style=for-the-badge&logo=docker&logoColor=060712" alt="Docker Support" />
  <img src="https://img.shields.io/badge/Theme-Dark%20Pink%20%26%20Blue-ff2e97?style=for-the-badge" alt="Dark Pink & Blue Theme" />
  <img src="https://img.shields.io/badge/Built%20with-Antigravity%20%7C%20Gemini%204%20Neon-00d4ff?style=for-the-badge" alt="Built with Antigravity Gemini 4 Neon" />
  <a href="./LICENSE"><img src="https://img.shields.io/badge/License-MIT-a855f7?style=for-the-badge" alt="MIT License" /></a>
</p>

<p>
  <a href="#-features">Features</a> •
  <a href="#-architecture">Architecture</a> •
  <a href="#-quick-start">Quick Start</a> •
  <a href="#-production-deployment">Production Setup</a> •
  <a href="#-free-phone-push-notifications">Phone Alerts</a> •
  <a href="#-security">Security</a>
</p>

</div>

---

## ✨ Why SENTINEL?

Most homelab monitoring stacks require half a dozen separate services (Grafana, Prometheus, Portainer, Uptime Kuma, Dozzle, WebTTY, etc.). **SENTINEL** combines **13 essential server management & observability tools** into a single lightweight Python process using **only the Python standard library** — no `pip`, no `npm`, no external databases, and near-zero RAM overhead.

- **⚡ Zero Dependencies** — Runs out of the box on any Linux server with Python 3.10+.
- **🎨 Original Dark Pink & Blue Aesthetic** — Custom obsidian glassmorphism with glowing electric pink (`#ff2e97`) and cyan-blue (`#00d4ff`) telemetry visualizations.
- **📱 Mobile-First Navigation** — Slide-over drawer + fixed bottom tab bar designed for quick phone checks on the go.
- **🔒 Secure by Default** — Built-in PBKDF2-SHA256 login page, `HttpOnly` sessions, brute-force IP rate limiting, and reverse-proxy / Cloudflare Access ready.

---

## 🧩 Features

### Core Operations
| Module | Route | Capabilities |
| :--- | :---: | :--- |
| **System Monitor** | `/` | Real-time CPU (per-core heatmap + stacked user/sys/iowait bar), Memory & Swap, 60-sample glowing Canvas waveforms (CPU/RAM + Network & Disk I/O), thermal sensors, mounted disks, and normalized `0–100%` active processes. |
| **Linux Terminal** | `/terminal` | Full interactive Linux PTY shell over native RFC 6455 WebSockets (`/ws/terminal`) with custom ANSI/VT100 color rendering, dynamic resize, quick-run diagnostic chips, direct container shells (`docker exec -it`), and HTTP fallback. |
| **Docker Fleet** | `/docker` | Fast parallel Unix-socket Engine client (with CLI fallback) and background stats caching (~60 ms refreshes), live ticking container lifetimes, one-click full ID copy, CPU/RAM bars, running-only health badges, ports/networks, Start/Stop/Restart/Pause/Remove, live Logs modal, Inspect modal, and Cards/Table views. |

### Observability & Security
| Module | Route | Capabilities |
| :--- | :---: | :--- |
| **Logs Visualizer** | `/logs` | Unified viewer for Systemd Journal (`journalctl`), `/var/log` files, and Docker container logs with a stacked severity histogram, regex/text highlight search, auto-tail, and `.log` export. |
| **Service Uptime** | `/uptime` | HTTP/HTTPS availability probes with 45-bar visual heartbeat strips, response-time stats (current/avg/min/max), HTTPS TLS certificate expiry countdown, and complete outage/interruption history. |
| **Alert Center** | `/alerts` | Live threshold & condition engine (CPU, RAM, Disk, Thermals, Load, Uptime, TLS expiry, Docker health/OOM/crashes ignoring clean/manual stops, Stale Backups) with per-rule **sustain checks**, **anti-flapping hysteresis**, **notification cooldowns** (escalation, reminders, ack & recovery), global topbar bell, history timeline, and **100% free phone push notifications**. |
| **Security Watch** | `/security` | Automated **Security Posture Score (0–100)**, SSH hardening checks, deduplicated Listening Ports with Docker container owners & `LAN`/`VPN`/`LOCAL` scope tags, 24h SSH brute-force tracking, UFW/Fail2ban status, and Sentinel auth audit log. |

### Infrastructure & Energy
| Module | Route | Capabilities |
| :--- | :---: | :--- |
| **Update Manager** | `/updates` | Core installed software versions strip, pending APT & security patches with per-package **Update** & **Upgrade All** buttons, searchable installed packages (`dpkg-query`), local Docker images, and update logs. |
| **Hardware Inventory** | `/hardware` | Deep hardware specs: CPU architecture/caches/flags, Motherboard & BIOS (`/sys/class/dmi/id`), RAM, physical storage drives (`lsblk` NVMe/SSD/HDD), and filterable PCI/USB devices. |
| **Network Map** | `/network` | Interactive radial **Cluster View** Canvas graph mapping your Host hub, Gateway, VPN, Docker networks, containers, published ports, and LAN ARP neighbors (drag, pan, zoom, hover highlight, node inspector). |
| **Connection History** | `/connections` | Unified timeline of SSH/Linux sessions (`last`), Sentinel web logins, Apache access logs, top IPs/users, and live established TCP peers. |
| **Backup Monitor** | `/backups` | Monitors local archive directories and `rclone` cloud remotes for freshness, archive count, retention, and total storage size — plus cron/script discovery and stale-backup alerts. |
| **Power & Cost** | `/power` | Live electricity draw (Intel RAPL or calibrated wall-power model), real-history-first **Day / Week / Month / Year** cost calculator (with Peak/Off-Peak dual tariff support), Watts & Cost evolution charts, and an interactive What-If simulator. |

---

## 🏗 Architecture

```mermaid
flowchart LR
    Browser["Browser / Mobile App"] -->|HTTPS & WSS| Proxy["Apache2 / Cloudflare Tunnel"]
    Proxy -->|HTTP 127.0.0.1:8095| Server["SENTINEL asyncio Server"]
    Proxy -->|WS /ws/terminal| Server

    Server --> Telemetry["/proc & /sys Telemetry + Power Meter"]
    Server --> PTY["Linux PTY Shell"]
    Server --> Docker["/var/run/docker.sock (Parallel Pool)"]
    Server --> Obs["Journalctl / Uptime / Alerts / Security"]
    Server --> Infra["APT / DMI / Network Map / Rclone Backups"]
    Obs -->|Push Alerts| Phone["Phone Push (ntfy / Telegram / Discord)"]
```

---

## 🚀 Quick Start

### Requirements
- Linux (Debian, Ubuntu, Fedora, Arch, Raspberry Pi OS, etc.)
- **Python 3.10+** (standard library only — zero `pip install` needed)
- Optional: Docker Engine (for Docker Fleet & Network Map), `rclone` (for cloud backup checks), `journalctl` (for systemd logs)

### Run Locally
```bash
git clone https://github.com/AzuuuKo/Sentinel.git
cd Sentinel
python3 run.py --host 127.0.0.1 --port 8095
```

Open **`http://127.0.0.1:8095`** in your browser. On first launch, SENTINEL displays the **First-Time Admin Setup** page to create your admin credentials (after which setup mode locks permanently).

You can also manage accounts anytime from the CLI:
```bash
python3 run.py auth set-user <username>
python3 run.py auth list
python3 run.py auth delete <username>
```

### Environment Variables
| Variable | Default | Description |
| :--- | :--- | :--- |
| `SENTINEL_HOST` | `0.0.0.0` | Default bind address when `--host` is not passed to `run.py`. |
| `SENTINEL_PORT` | `8080` | Default listening port when `--port` is not passed to `run.py`. |
| `SENTINEL_DATA_DIR` | `./data` | Directory storing runtime configs (`config/`) and history/sessions (`state/`). Legacy root-level JSON files are auto-migrated on startup. |
| `DOCKER_SOCKET` | `/var/run/docker.sock` | Path to the Docker Engine Unix socket. |
| `SENTINEL_PUBLIC_URL` | *(empty)* | Optional dashboard URL attached as the tap/click link on `ntfy` push notifications. |

---

## 🛠 Production Deployment

SENTINEL ships with ready-to-use deployment assets in [`deploy/`](./deploy):

### 1. Systemd Service + Apache2 Reverse Proxy (HTTP + WebSocket)
Edit `User=` / `Group=` in [`deploy/systemd/sentinel.service`](./deploy/systemd/sentinel.service) if your Linux user differs, then run:
```bash
sudo SENTINEL_DOMAIN=sentinel.example.com /opt/Sentinel/deploy/install.sh
```
This installs `sentinel.service` bound strictly to `127.0.0.1:8095` (with `docker`, `adm`, and `systemd-journal` supplementary groups for non-root read access to Docker and system logs) and configures Apache2 with WebSocket proxying for `/ws/terminal`.

### 2. Optional: Scoped 1-Click APT Updates from the UI
Review the target Linux user in [`deploy/scripts/enable-apt-updates.sh`](./deploy/scripts/enable-apt-updates.sh) (defaults to `ob1`), then run:
```bash
sudo /opt/Sentinel/deploy/scripts/enable-apt-updates.sh
```
Creates a strictly scoped `/etc/sudoers.d/sentinel-apt` rule allowing non-interactive `apt-get` upgrades only — never full root access.

### 3. Optional: Host Firewall (UFW) + Fail2ban
Review the LAN/VPN subnet rules in [`deploy/scripts/setup-security.sh`](./deploy/scripts/setup-security.sh) to match your network, then run:
```bash
sudo /opt/Sentinel/deploy/scripts/setup-security.sh
```
Installs and configures UFW (lockout-safe defaults preserving SSH, VPN, and LAN/Docker proxy traffic) alongside Fail2ban's `sshd` systemd jail.

---

## 📱 Free Phone Push Notifications

SENTINEL supports **100% free** real-time push notifications to iOS and Android directly from **`/alerts`**:

- **`ntfy` (Recommended — No Account Needed)**:
  1. Install the free **ntfy** app (iOS App Store, Google Play, or F-Droid).
  2. Open **Alert Center (`/alerts`)** in SENTINEL and copy your auto-generated private topic name.
  3. Tap **`+`** in the ntfy app, paste your topic, enable **ntfy Phone Push** in SENTINEL, and click **Send Test to Phone**.
- **Telegram Bot**: Paste your `@BotFather` token and Chat ID.
- **Discord / Slack / Generic Webhook**: Paste any webhook URL for rich color-coded alert embeds.
- **Granular Event Routing**: Toggle push delivery per event category (`critical`, `warning`, `resolved`, and `security` events such as failed Sentinel logins or brute-force lockouts). Set `SENTINEL_PUBLIC_URL` to make `ntfy` notifications open your dashboard on tap.

---

## 🔐 Security

Because SENTINEL provides an interactive Linux terminal and Docker container controls:
- **Always** keep it bound to `127.0.0.1` behind HTTPS (Apache2 / Nginx / Caddy / Cloudflare Tunnel).
- Built-in authentication uses **PBKDF2-SHA256** (310,000 iterations), `HttpOnly` + `SameSite=Lax` (`Secure` over HTTPS) session cookies (24h default / 14d remember-me), and IP brute-force rate limiting (8 failed attempts per 5 minutes) with optional push alerts on failures and lockouts.
- For public internet exposure, pair SENTINEL's built-in login page with **Cloudflare Access (Passkey / Zero Trust)** or access it exclusively over a private VPN (**Tailscale / WireGuard**).
- Sensitive credentials, sessions, audit logs, and notification secrets (`data/config/auth.json`, `data/config/notifications.json`, `data/state/sessions.json`, `data/state/auth_audit.json`) are stored locally with `0600` permissions, and the entire [`data/`](./data) runtime directory is excluded from Git via [`.gitignore`](./.gitignore).

---

## 📁 Project Structure

```text
Sentinel/
├── run.py                          # Main CLI entrypoint (server & `auth` user management)
├── deploy/                         # Production deployment & ops assets
│   ├── install.sh                  # Systemd + Apache2 installer
│   ├── systemd/sentinel.service    # Systemd unit file
│   ├── apache/sentinel.conf        # Apache2 VirtualHost (HTTP + WebSocket)
│   ├── scripts/                    # Scoped APT updates & UFW/Fail2ban hardening scripts
│   └── backups/                    # Encrypted rclone backup scripts & cron setup
├── data/                           # Runtime configs & state (gitignored, auto-created)
│   ├── config/                     # User configs & credentials (auth, alerts, notifications, power, uptime, backups, docker)
│   └── state/                      # Runtime history, sessions & audit logs
├── sentinel/                       # Zero-dependency Python backend
│   ├── __main__.py                 # `python3 -m sentinel` entrypoint
│   ├── cli.py                      # Unified server & auth CLI
│   ├── paths.py                    # Centralized DataLayout, atomic JSON I/O & legacy migration
│   ├── core/                       # Core runtime infrastructure
│   │   ├── server.py               # Async HTTP/1.1 + RFC 6455 WebSocket server
│   │   ├── auth.py                 # PBKDF2-SHA256 auth, sessions, rate limiter & audit log
│   │   ├── proxy.py                # Authenticated reverse proxy for Docker service UIs
│   │   └── terminal.py             # Async PTY session manager
│   └── modules/                    # Domain monitoring & management modules
│       ├── monitor.py              # /proc & /sys real-time Linux telemetry
│       ├── docker.py               # Parallel Docker Unix-socket client, CLI fallback & stats cache
│       ├── logs.py                 # Systemd journal, /var/log & Docker log aggregator
│       ├── uptime.py               # HTTP/HTTPS availability probes & outage history
│       ├── alerts.py               # Alert engine (sustain, hysteresis, cooldowns & smart Docker checks)
│       ├── notifier.py             # Free phone push dispatcher (ntfy, Telegram, Webhook)
│       ├── security.py             # Hardening checks, port mapper & SSH intrusion stats
│       ├── updates.py              # APT packages, upgrades & Docker images
│       ├── hardware.py             # DMI motherboard/BIOS, CPU, RAM, drives & PCI/USB
│       ├── network.py              # Host interfaces, routes, ARP neighbors & Docker nets
│       ├── connections.py          # SSH, Sentinel auth, web access & live TCP peers
│       ├── backups.py              # Local & rclone backup freshness monitor
│       └── power.py                # Real-history electricity consumption & cost engine
└── static/                         # Vanilla HTML/CSS/JS frontend (no build step)
    ├── index.html                  # Main 13-module SPA shell
    ├── login.html                  # Dark pink-and-blue login & first-run setup page
    ├── css/style.css               # Obsidian dark pink & blue design system + mobile nav
    └── js/                         # Modular per-page scripts & Canvas visualizers
```

---

## 📄 License

Distributed under the **MIT License**. See [`LICENSE`](./LICENSE) for details.

---

<div align="center">
  <sub>Built with <strong>Antigravity</strong> powered by <strong>Gemini 4 Neon</strong>.</sub>
</div>
