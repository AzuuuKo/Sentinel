"""Connection History Tracker (SSH logins, Sentinel Web Auth, Apache access & live TCP)."""

from __future__ import annotations

import collections
import datetime
import json
import os
import re
import shutil
import subprocess
from typing import Any

from ..core.auth import AuthManager


APACHE_LOG_RE = re.compile(
    r'^(\S+)\s+\S+\s+(\S+)\s+\[([^\]]+)\]\s+"([A-Z]+)\s+([^"\s]+)[^"]*"\s+(\d{3})\s+\S+\s+"[^"]*"\s+"([^"]*)"'
)


def _run_cmd(cmd: list[str], timeout: float = 4.0) -> str:
    env = os.environ.copy()
    env["LC_ALL"] = "C"
    try:
        return subprocess.check_output(cmd, stderr=subprocess.DEVNULL, text=True, timeout=timeout, env=env)
    except Exception:
        return ""


def _parse_last_logins(limit: int = 60) -> list[dict[str, Any]]:
    if not shutil.which("last"):
        return []
    out = _run_cmd(["last", "-F", "-i", "-n", str(limit)])
    entries: list[dict[str, Any]] = []
    for line in out.splitlines():
        s = line.strip()
        if not s or s.startswith(("wtmp begins", "reboot", "shutdown")):
            continue
        # Format: user tty ip Day Mon DD HH:MM:SS YYYY - ... (duration)
        parts = s.split()
        if len(parts) < 8:
            continue
        user, tty, ip = parts[0], parts[1], parts[2]
        rest = " ".join(parts[3:])
        still = "still logged in" in rest.lower()
        dur_m = re.search(r"\(([^)]+)\)\s*$", rest)
        duration = "active" if still else (dur_m.group(1) if dur_m else "-")
        time_str = rest.split(" - ")[0].split(" still")[0].strip()
        entries.append({
            "source": "ssh",
            "user": user,
            "ip": ip,
            "service": tty,
            "time": time_str,
            "duration": duration,
            "status": "active" if still else "closed",
            "detail": f"Linux session on {tty}",
        })
    return entries


def _parse_live_tcp(limit: int = 50) -> list[dict[str, Any]]:
    if not shutil.which("ss"):
        return []
    out = _run_cmd(["ss", "-tnpH", "state", "established"])
    conns: list[dict[str, Any]] = []
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 4:
            continue
        local, peer = parts[2], parts[3]
        proc_raw = " ".join(parts[4:]) if len(parts) > 4 else ""
        pm = re.search(r'"([^"]+)"', proc_raw)
        proc = pm.group(1) if pm else "-"
        p_host, _, p_port = peer.rpartition(":")
        l_host, _, l_port = local.rpartition(":")
        p_host = p_host.strip("[]")
        if p_host in ("127.0.0.1", "::1") and proc == "-":
            continue
        conns.append({
            "remote_ip": p_host,
            "remote_port": p_port,
            "local_port": l_port,
            "process": proc,
        })
        if len(conns) >= limit:
            break
    return conns


def _parse_sentinel_apache_access(limit: int = 60) -> list[dict[str, Any]]:
    path = "/var/log/apache2/sentinel-access.log"
    if not os.path.isfile(path) or not os.access(path, os.R_OK):
        return []
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            sz = fh.tell()
            fh.seek(max(0, sz - 65536))
            lines = fh.read().decode("utf-8", errors="replace").splitlines()
    except OSError:
        return []

    rows: list[dict[str, Any]] = []
    for line in reversed(lines):
        m = APACHE_LOG_RE.match(line)
        if not m:
            continue
        ip, user, ts, method, req_path, status, ua = m.groups()
        # Focus on meaningful page / auth hits rather than high-frequency /api/system polls
        if req_path.startswith(("/api/system", "/api/alerts", "/css/", "/js/")):
            continue
        rows.append({
            "source": "web",
            "user": user if user != "-" else "web",
            "ip": ip,
            "service": f"HTTP {status}",
            "time": ts.split()[0],
            "duration": "-",
            "status": "ok" if int(status) < 400 else "failed",
            "detail": f"{method} {req_path} ({ua[:45]})",
        })
        if len(rows) >= limit:
            break
    return rows


class ConnectionHistoryManager:
    """Aggregates Sentinel logins, SSH history, live TCP peers, and web access."""

    def __init__(self, auth: AuthManager) -> None:
        self.auth = auth

    def snapshot(self) -> dict[str, Any]:
        audit = self.auth.get_audit_summary()
        sentinel_rows: list[dict[str, Any]] = []
        for ev in audit.get("events", []):
            tstr = datetime.datetime.fromtimestamp(ev.get("ts", 0)).strftime("%Y-%m-%d %H:%M:%S")
            sentinel_rows.append({
                "source": "sentinel",
                "user": ev.get("username") or "?",
                "ip": ev.get("ip") or "unknown",
                "service": "Sentinel Web",
                "time": tstr,
                "duration": "-",
                "status": "ok" if ev.get("ok") else "failed",
                "detail": f"{ev.get('event')}: {ev.get('detail') or ''}".strip(": "),
            })

        ssh_rows = _parse_last_logins(50)
        web_rows = _parse_sentinel_apache_access(40)
        live_tcp = _parse_live_tcp(50)

        # Combine into unified history
        all_rows = sentinel_rows + ssh_rows + web_rows

        ip_counter: collections.Counter[str] = collections.Counter()
        user_counter: collections.Counter[str] = collections.Counter()
        for r in all_rows:
            if r["ip"] and r["ip"] not in ("0.0.0.0", "unknown", "-"):
                ip_counter[r["ip"]] += 1
            if r["user"] and r["user"] not in ("?", "-", "web"):
                user_counter[r["user"]] += 1

        return {
            "summary": {
                "total_events": len(all_rows),
                "unique_ips": len(ip_counter),
                "active_sentinel_sessions": audit.get("active_sessions", 0),
                "live_tcp_connections": len(live_tcp),
                "failed_events": sum(1 for r in all_rows if r["status"] == "failed"),
            },
            "top_ips": [{"ip": ip, "count": cnt} for ip, cnt in ip_counter.most_common(8)],
            "top_users": [{"user": u, "count": cnt} for u, cnt in user_counter.most_common(8)],
            "history": all_rows[:120],
            "live_tcp": live_tcp,
        }
