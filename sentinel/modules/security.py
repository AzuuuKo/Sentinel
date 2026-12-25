"""Linux Security Monitoring: SSH/auth events, listening ports, firewall, hardening & posture score."""

from __future__ import annotations

import collections
import datetime
import json
import os
import re
import shutil
import subprocess
import time
from typing import Any

from ..core.auth import AuthManager


FAIL_SSH_RE = re.compile(
    r"(?:Failed password|Invalid user|Authentication failure|Connection closed by authenticating user).*?(?:from\s+([\da-fA-F:.]+))?",
    re.I,
)
ACCEPT_SSH_RE = re.compile(
    r"Accepted\s+(\S+)\s+for\s+(\S+)\s+from\s+([\da-fA-F:.]+)",
    re.I,
)
SUDO_RE = re.compile(r"(\S+)\s*:\s*.*COMMAND=(.+)")


def _read_text(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


def _parse_sshd_config() -> dict[str, str]:
    settings: dict[str, str] = {}
    # Debian includes /etc/ssh/sshd_config.d/*.conf at the top of sshd_config (first-match-wins)
    paths: list[str] = []
    d_dir = "/etc/ssh/sshd_config.d"
    if os.path.isdir(d_dir):
        try:
            for fname in sorted(os.listdir(d_dir)):
                if fname.endswith(".conf"):
                    paths.append(os.path.join(d_dir, fname))
        except OSError:
            pass
    paths.append("/etc/ssh/sshd_config")
    for p in paths:
        for line in _read_text(p).splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split(None, 1)
            if len(parts) == 2:
                k = parts[0].lower()
                if k not in settings:
                    settings[k] = parts[1].strip()
    return settings


WELL_KNOWN_HOST_PORTS = {
    ("tcp", 22): "sshd",
    ("tcp", 80): "apache2",
    ("tcp", 443): "apache2/https",
    ("udp", 41641): "tailscaled",
}


def _build_docker_port_map(docker: Any) -> dict[tuple[str, int], str]:
    mapping: dict[tuple[str, int], str] = {}
    if docker is None:
        return mapping
    try:
        dk = docker.list_containers(include_stats=False)
        if not dk.get("available"):
            return mapping
        for c in dk.get("containers") or []:
            cname = c.get("name", "")
            for p in c.get("ports") or []:
                # Format: [ip:]pub->priv/proto
                if "->" not in p:
                    continue
                left, _, right = p.partition("->")
                proto = right.split("/")[-1].lower() if "/" in right else "tcp"
                pub_str = left.rsplit(":", 1)[-1]
                try:
                    pub_port = int(pub_str)
                except ValueError:
                    continue
                mapping[(proto, pub_port)] = f"docker:{cname}"
    except Exception:
        pass
    return mapping


def _scan_listening_ports(docker: Any = None) -> list[dict[str, Any]]:
    ss_bin = shutil.which("ss")
    if not ss_bin:
        return []
    try:
        out = subprocess.check_output(
            [ss_bin, "-tulnpH"],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=4,
        )
    except Exception:
        return []

    docker_ports = _build_docker_port_map(docker)
    grouped: dict[tuple[str, int, str], dict[str, Any]] = {}

    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 5:
            continue
        proto = parts[0].lower()
        local = parts[4]
        proc_raw = " ".join(parts[6:]) if len(parts) > 6 else ""
        proc_m = re.search(r'"([^"]+)"', proc_raw)
        process = proc_m.group(1) if proc_m else ""

        if local.startswith("["):
            host, _, port_s = local.rpartition(":")
            host = host.strip("[]")
        else:
            host, _, port_s = local.rpartition(":")
        host = host.replace("]", "")
        try:
            port_num = int(port_s)
        except ValueError:
            continue

        # Classify scope: local | vpn | lan
        if host in ("127.0.0.1", "::1") or host.startswith("127."):
            scope = "local"
            addr_label = host
        elif "%tailscale" in host or "%wg" in host or "%tun" in host or (proto == "udp" and port_num == 41641):
            scope = "vpn"
            addr_label = host.split("%")[0] if "%" in host else ("0.0.0.0/::" if host in ("0.0.0.0", "::", "*") else host)
            if not process:
                process = "tailscaled"
        else:
            scope = "lan"
            addr_label = host

        if not process:
            process = docker_ports.get((proto, port_num)) or WELL_KNOWN_HOST_PORTS.get((proto, port_num)) or "-"

        # Merge IPv4 + IPv6 wildcard pairs (0.0.0.0 + ::) on the same (proto, port, scope)
        group_key = (proto, port_num, scope)
        if group_key in grouped:
            entry = grouped[group_key]
            if addr_label not in entry["_addrs"]:
                entry["_addrs"].append(addr_label)
            if entry["process"] == "-" and process != "-":
                entry["process"] = process
        else:
            grouped[group_key] = {
                "proto": proto,
                "port": port_num,
                "scope": scope,
                "exposed": scope == "lan",
                "process": process,
                "_addrs": [addr_label],
            }

    ports: list[dict[str, Any]] = []
    for entry in grouped.values():
        addrs = entry.pop("_addrs")
        if set(addrs) >= {"0.0.0.0", "::"}:
            entry["address"] = "0.0.0.0 / ::"
        else:
            entry["address"] = ", ".join(addrs[:2])
        ports.append(entry)

    scope_order = {"lan": 0, "vpn": 1, "local": 2}
    ports.sort(key=lambda p: (scope_order.get(p["scope"], 9), p["port"], p["proto"]))
    return ports[:60]


def _scan_active_sessions() -> list[dict[str, str]]:
    sessions: list[dict[str, str]] = []
    who_bin = shutil.which("who")
    if not who_bin:
        return sessions
    try:
        out = subprocess.check_output([who_bin], stderr=subprocess.DEVNULL, text=True, timeout=3)
        for line in out.splitlines():
            parts = line.split()
            if len(parts) >= 4:
                sessions.append({
                    "user": parts[0],
                    "tty": parts[1],
                    "since": f"{parts[2]} {parts[3]}",
                    "from": parts[4].strip("()") if len(parts) >= 5 else "local",
                })
    except Exception:
        pass
    return sessions


def _scan_ssh_and_sudo_events() -> dict[str, Any]:
    journalctl = shutil.which("journalctl")
    failed_events: list[dict[str, Any]] = []
    accepted_events: list[dict[str, Any]] = []
    sudo_events: list[dict[str, Any]] = []
    ip_counts: collections.Counter[str] = collections.Counter()
    journal_accessible = True

    if journalctl:
        try:
            proc = subprocess.run(
                [journalctl, "-n", "400", "--since", "24 hours ago", "-o", "json", "--no-pager",
                 "-t", "sshd", "-t", "sudo", "-u", "ssh", "-u", "sshd"],
                capture_output=True, text=True, timeout=5,
            )
            if proc.returncode != 0 and not proc.stdout.strip():
                journal_accessible = False
            for line in proc.stdout.splitlines():
                if not line.strip():
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                msg = str(obj.get("MESSAGE", ""))
                usec = obj.get("__REALTIME_TIMESTAMP")
                ts = int(usec) / 1_000_000.0 if usec and str(usec).isdigit() else time.time()
                tstr = datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")
                ident = str(obj.get("SYSLOG_IDENTIFIER") or "")

                if ident == "sudo":
                    sm = SUDO_RE.search(msg)
                    if sm:
                        sudo_events.append({"time": tstr, "user": sm.group(1), "command": sm.group(2)[:120]})
                    continue

                am = ACCEPT_SSH_RE.search(msg)
                if am:
                    accepted_events.append({
                        "time": tstr,
                        "method": am.group(1),
                        "user": am.group(2),
                        "ip": am.group(3),
                    })
                    continue

                fm = FAIL_SSH_RE.search(msg)
                if fm:
                    ip = fm.group(1) or "unknown"
                    if ip != "unknown":
                        ip_counts[ip] += 1
                    failed_events.append({"time": tstr, "ip": ip, "message": msg[:140]})
        except Exception:
            journal_accessible = False

    top_ips = [{"ip": ip, "count": cnt} for ip, cnt in ip_counts.most_common(10)]
    return {
        "journal_accessible": journal_accessible,
        "failed_24h": len(failed_events),
        "accepted_24h": len(accepted_events),
        "top_offending_ips": top_ips,
        "recent_failed": list(reversed(failed_events[-25:])),
        "recent_accepted": list(reversed(accepted_events[-15:])),
        "recent_sudo": list(reversed(sudo_events[-15:])),
    }


def _check_firewall_and_f2b() -> dict[str, Any]:
    ufw_status = "not_installed"
    ufw_bin = shutil.which("ufw") or ("/usr/sbin/ufw" if os.path.isfile("/usr/sbin/ufw") else None)
    if ufw_bin or os.path.isfile("/etc/ufw/ufw.conf"):
        ufw_conf = _read_text("/etc/ufw/ufw.conf")
        svc_active = False
        try:
            proc = subprocess.run(["systemctl", "is-active", "ufw"], capture_output=True, text=True, timeout=3)
            svc_active = proc.stdout.strip() == "active"
        except Exception:
            pass
        if re.search(r"^\s*ENABLED\s*=\s*yes\b", ufw_conf, re.M | re.I) and svc_active:
            ufw_status = "active"
        elif ufw_conf:
            ufw_status = "inactive"
        elif ufw_bin:
            try:
                proc = subprocess.run([ufw_bin, "status"], capture_output=True, text=True, timeout=3)
                out = (proc.stdout + proc.stderr).lower()
                if "status: active" in out:
                    ufw_status = "active"
                elif "status: inactive" in out:
                    ufw_status = "inactive"
                else:
                    ufw_status = "requires_root"
            except Exception:
                ufw_status = "unknown"

    f2b_status = "not_installed"
    if shutil.which("fail2ban-client") or os.path.isfile("/usr/bin/fail2ban-client"):
        try:
            proc = subprocess.run(["systemctl", "is-active", "fail2ban"], capture_output=True, text=True, timeout=3)
            f2b_status = proc.stdout.strip() or "inactive"
        except Exception:
            f2b_status = "unknown"

    return {"ufw": ufw_status, "fail2ban": f2b_status}


class SecurityMonitor:
    """Aggregates Linux security telemetry, Sentinel auth audit, and posture checks."""

    def __init__(self, auth: AuthManager, docker: Any = None) -> None:
        self.auth = auth
        self.docker = docker
        self._apt_cache_ts = 0.0
        self._apt_upgradable = -1
        self._apt_security = -1

    def _check_apt_updates(self) -> tuple[int, int]:
        now = time.monotonic()
        if self._apt_upgradable >= 0 and (now - self._apt_cache_ts) < 900:
            return self._apt_upgradable, self._apt_security
        self._apt_cache_ts = now
        apt_bin = shutil.which("apt-get")
        if not apt_bin:
            return 0, 0
        try:
            out = subprocess.check_output(
                [apt_bin, "-s", "upgrade"],
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=6,
            )
            inst_lines = [l for l in out.splitlines() if l.startswith("Inst ")]
            sec_lines = [l for l in inst_lines if "security" in l.lower()]
            self._apt_upgradable = len(inst_lines)
            self._apt_security = len(sec_lines)
        except Exception:
            self._apt_upgradable = 0
            self._apt_security = 0
        return self._apt_upgradable, self._apt_security

    def snapshot(self) -> dict[str, Any]:
        ports = _scan_listening_ports(self.docker)
        sessions = _scan_active_sessions()
        ssh_data = _scan_ssh_and_sudo_events()
        sshd_cfg = _parse_sshd_config()
        fw = _check_firewall_and_f2b()
        apt_total, apt_sec = self._check_apt_updates()
        sentinel_audit = self.auth.get_audit_summary()

        # Compute Security Posture Checks & Score (0–100)
        checks: list[dict[str, Any]] = []
        score = 100

        # 1. Sentinel Web Auth enabled
        if self.auth.has_users():
            checks.append({"id": "sentinel_auth", "title": "Sentinel Web Authentication", "status": "pass", "detail": f"{len(self.auth.list_users())} local account(s) active with PBKDF2-SHA256"})
        else:
            score -= 25
            checks.append({"id": "sentinel_auth", "title": "Sentinel Web Authentication", "status": "fail", "detail": "No local admin account configured yet (first-run setup open)"})

        # 2. SSH Root Login
        root_login = sshd_cfg.get("permitrootlogin", "prohibit-password").lower()
        if root_login in ("no", "prohibit-password", "without-password"):
            checks.append({"id": "ssh_root", "title": "SSH Root Login", "status": "pass", "detail": f"PermitRootLogin = {root_login}"})
        else:
            score -= 15
            checks.append({"id": "ssh_root", "title": "SSH Root Login", "status": "warn", "detail": f"PermitRootLogin = {root_login} (recommend 'no' or 'prohibit-password')"})

        # 3. SSH Password Auth
        pw_auth = sshd_cfg.get("passwordauthentication", "yes").lower()
        if pw_auth == "no":
            checks.append({"id": "ssh_pass", "title": "SSH Password Authentication", "status": "pass", "detail": "Key-only SSH authentication enforced"})
        else:
            score -= 10
            checks.append({"id": "ssh_pass", "title": "SSH Password Authentication", "status": "warn", "detail": "PasswordAuthentication enabled (SSH keys recommended)"})

        # 4. Security Updates
        if apt_sec == 0:
            checks.append({"id": "apt_sec", "title": "Pending Security Patches", "status": "pass", "detail": f"0 security updates pending ({apt_total} total upgradable)"})
        else:
            score -= min(20, apt_sec * 4)
            checks.append({"id": "apt_sec", "title": "Pending Security Patches", "status": "warn", "detail": f"{apt_sec} security update(s) pending ({apt_total} total)"})

        # 5. Failed SSH burst check
        if ssh_data["failed_24h"] > 50:
            score -= 15
            checks.append({"id": "ssh_brute", "title": "SSH Brute-Force Activity (24h)", "status": "warn", "detail": f"{ssh_data['failed_24h']} failed SSH attempts in the last 24h"})
        else:
            checks.append({"id": "ssh_brute", "title": "SSH Brute-Force Activity (24h)", "status": "pass", "detail": f"{ssh_data['failed_24h']} failed SSH attempts in the last 24h"})

        # 6. Firewall / Fail2ban
        if fw["ufw"] == "active" or fw["fail2ban"] == "active":
            checks.append({"id": "firewall", "title": "Host Firewall / Intrusion Prevention", "status": "pass", "detail": f"UFW: {fw['ufw']} · Fail2ban: {fw['fail2ban']}"})
        else:
            score -= 10
            checks.append({"id": "firewall", "title": "Host Firewall / Intrusion Prevention", "status": "warn", "detail": f"UFW: {fw['ufw']} · Fail2ban: {fw['fail2ban']} (consider enabling UFW or Fail2ban)"})

        score = max(0, min(100, score))
        exposed_count = sum(1 for p in ports if p["exposed"])

        return {
            "score": score,
            "summary": {
                "exposed_ports": exposed_count,
                "total_ports": len(ports),
                "active_ssh_sessions": len(sessions),
                "failed_ssh_24h": ssh_data["failed_24h"],
                "sentinel_active_sessions": sentinel_audit["active_sessions"],
                "sentinel_failed_logins": sentinel_audit["failed_count"],
                "apt_security_updates": apt_sec,
                "apt_total_updates": apt_total,
            },
            "checks": checks,
            "ports": ports,
            "active_sessions": sessions,
            "ssh": ssh_data,
            "firewall": fw,
            "sentinel_auth": sentinel_audit,
        }
