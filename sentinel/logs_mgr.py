"""Unified Linux & Docker Logs Visualizer backend."""

from __future__ import annotations

import datetime
import json
import os
import re
import shutil
import subprocess
import time
from typing import Any

from .docker_mgr import DockerManager


LOG_ROOT = "/var/log"
SYSLOG_LEVEL_MAP = {
    "0": "error", "1": "error", "2": "error", "3": "error",
    "4": "warn",
    "5": "info", "6": "info",
    "7": "debug",
}
ERROR_RE = re.compile(r"\b(error|err|crit|critical|fatal|panic|failed|failure|exception|traceback|denied|refused|segfault|oom)\b", re.I)
WARN_RE = re.compile(r"\b(warn|warning|deprecated|timeout|retry|throttl|invalid|unauthorized)\b", re.I)
DEBUG_RE = re.compile(r"\b(debug|trace)\b", re.I)
ISO_TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)")


def _classify_line(text: str, priority: str | None = None) -> str:
    if priority is not None and str(priority) in SYSLOG_LEVEL_MAP:
        return SYSLOG_LEVEL_MAP[str(priority)]
    if ERROR_RE.search(text):
        return "error"
    if WARN_RE.search(text):
        return "warn"
    if DEBUG_RE.search(text):
        return "debug"
    return "info"


def _tail_file_lines(path: str, limit: int) -> list[str]:
    """Read last `limit` lines efficiently from a text file."""
    with open(path, "rb") as fh:
        fh.seek(0, os.SEEK_END)
        size = fh.tell()
        block = 8192
        data = b""
        pos = size
        while pos > 0 and data.count(b"\n") <= limit + 2:
            read_sz = min(block, pos)
            pos -= read_sz
            fh.seek(pos)
            data = fh.read(read_sz) + data
            if len(data) > 2 * 1024 * 1024:
                break
    lines = data.decode("utf-8", errors="replace").splitlines()
    return lines[-limit:]


def _build_histogram(entries: list[dict[str, Any]], buckets: int = 24) -> list[dict[str, Any]]:
    if not entries:
        return []
    ts_list = [e["ts"] for e in entries if e.get("ts")]
    if len(ts_list) >= 2 and max(ts_list) > min(ts_list):
        tmin, tmax = min(ts_list), max(ts_list)
        span = max(1.0, tmax - tmin)
        hist = [{"label": "", "error": 0, "warn": 0, "info": 0, "total": 0} for _ in range(buckets)]
        for i in range(buckets):
            bt = tmin + (span * (i + 0.5) / buckets)
            hist[i]["label"] = datetime.datetime.fromtimestamp(bt).strftime("%H:%M")
        for e in entries:
            ts = e.get("ts") or tmax
            idx = min(buckets - 1, max(0, int(((ts - tmin) / span) * buckets)))
            lvl = e.get("level", "info")
            key = lvl if lvl in ("error", "warn") else "info"
            hist[idx][key] += 1
            hist[idx]["total"] += 1
        return hist

    # Fallback: bucket evenly by line index
    n = len(entries)
    b = min(buckets, max(1, n))
    hist = [{"label": f"#{i + 1}", "error": 0, "warn": 0, "info": 0, "total": 0} for i in range(b)]
    for idx, e in enumerate(entries):
        bi = min(b - 1, int((idx / n) * b))
        lvl = e.get("level", "info")
        key = lvl if lvl in ("error", "warn") else "info"
        hist[bi][key] += 1
        hist[bi]["total"] += 1
    return hist


class LogsManager:
    """Discovers and queries systemd journal, /var/log files, and Docker container logs."""

    def __init__(self, docker: DockerManager) -> None:
        self.docker = docker
        self.journalctl_bin = shutil.which("journalctl")

    def list_sources(self) -> dict[str, Any]:
        journal_units: list[dict[str, Any]] = []
        journal_ok = False
        if self.journalctl_bin:
            journal_units.append({"id": "_all", "label": "All System Journal"})
            journal_units.append({"id": "_kernel", "label": "Kernel Ring Buffer (dmesg)"})
            common = ["sentinel.service", "apache2.service", "docker.service", "ssh.service", "sshd.service"]
            discovered: set[str] = set()
            try:
                out = subprocess.check_output(
                    ["systemctl", "list-units", "--type=service", "--state=running,failed", "--no-legend", "--no-pager"],
                    stderr=subprocess.DEVNULL,
                    text=True,
                    timeout=3,
                )
                for line in out.splitlines():
                    parts = line.split()
                    if parts and parts[0].endswith(".service"):
                        discovered.add(parts[0])
                journal_ok = True
            except Exception:
                pass
            ordered = [u for u in common if (u in discovered or u in ("sentinel.service", "apache2.service", "docker.service"))]
            for u in sorted(discovered):
                if u not in ordered:
                    ordered.append(u)
            for u in ordered[:35]:
                journal_units.append({"id": u, "label": u})

        files: list[dict[str, Any]] = []
        scan_dirs = [LOG_ROOT, os.path.join(LOG_ROOT, "apache2"), os.path.join(LOG_ROOT, "apt")]
        seen: set[str] = set()
        for d in scan_dirs:
            if not os.path.isdir(d):
                continue
            try:
                entries = sorted(os.listdir(d))
            except OSError:
                continue
            for name in entries:
                if name.endswith((".gz", ".xz", ".bz2", ".old")) or name.startswith("."):
                    continue
                full = os.path.join(d, name)
                if not os.path.isfile(full) or full in seen:
                    continue
                if not (name.endswith(".log") or name in ("syslog", "messages", "auth.log", "kern.log", "daemon.log")):
                    continue
                seen.add(full)
                rel = os.path.relpath(full, LOG_ROOT)
                readable = os.access(full, os.R_OK)
                size = 0
                try:
                    size = os.path.getsize(full)
                except OSError:
                    pass
                files.append({
                    "id": rel,
                    "label": f"/var/log/{rel}",
                    "readable": readable,
                    "size": size,
                })

        containers: list[dict[str, Any]] = []
        try:
            dk = self.docker.list_containers(include_stats=False)
            if dk.get("available"):
                for c in dk.get("containers", []):
                    containers.append({
                        "id": c["id"],
                        "label": f"{c['name']} ({c['state']})",
                        "state": c["state"],
                    })
        except Exception:
            pass

        return {
            "journal_available": bool(self.journalctl_bin),
            "journal_units": journal_units,
            "files": files,
            "containers": containers,
            "journal_ok": journal_ok,
        }

    def fetch_logs(
        self,
        source_type: str = "journal",
        source_id: str = "_all",
        lines: int = 250,
        level: str = "all",
        query: str = "",
    ) -> dict[str, Any]:
        lines = max(20, min(1500, int(lines or 250)))
        entries: list[dict[str, Any]] = []
        notice = ""

        if source_type == "journal":
            entries, notice = self._read_journal(source_id, lines)
        elif source_type == "file":
            entries, notice = self._read_log_file(source_id, lines)
        elif source_type == "docker":
            entries, notice = self._read_docker_logs(source_id, lines)
        else:
            notice = f"Unknown source type: {source_type}"

        # Counts before filtering
        counts = {"total": len(entries), "error": 0, "warn": 0, "info": 0, "debug": 0}
        for e in entries:
            lvl = e.get("level", "info")
            counts[lvl] = counts.get(lvl, 0) + 1

        filtered = entries
        if level and level != "all":
            filtered = [e for e in filtered if e.get("level") == level]
        if query:
            ql = query.lower()
            filtered = [
                e for e in filtered
                if ql in (e.get("message") or "").lower() or ql in (e.get("unit") or "").lower()
            ]

        histogram = _build_histogram(filtered, buckets=24)
        return {
            "ok": True,
            "source_type": source_type,
            "source_id": source_id,
            "notice": notice,
            "counts": counts,
            "matched": len(filtered),
            "histogram": histogram,
            "entries": filtered[-lines:],
        }

    def _read_journal(self, unit: str, lines: int) -> tuple[list[dict[str, Any]], str]:
        if not self.journalctl_bin:
            return [], "journalctl is not installed on this host."
        cmd = [self.journalctl_bin, "-n", str(lines), "-o", "json", "--no-pager"]
        if unit == "_kernel":
            cmd.append("-k")
        elif unit and unit != "_all":
            safe_unit = re.sub(r"[^a-zA-Z0-9_.@-]", "", unit)
            if safe_unit:
                cmd.extend(["-u", safe_unit])

        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=6)
        except Exception as exc:
            return [], f"Failed to execute journalctl: {exc}"

        entries: list[dict[str, Any]] = []
        for raw_line in proc.stdout.splitlines():
            raw_line = raw_line.strip()
            if not raw_line:
                continue
            try:
                obj = json.loads(raw_line)
            except json.JSONDecodeError:
                continue
            msg = obj.get("MESSAGE", "")
            if isinstance(msg, list):
                msg = bytes(msg).decode("utf-8", errors="replace")
            msg = str(msg)
            usec = obj.get("__REALTIME_TIMESTAMP")
            ts = int(usec) / 1_000_000.0 if usec and str(usec).isdigit() else time.time()
            ts_str = datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")
            prio = obj.get("PRIORITY")
            unit_name = obj.get("_SYSTEMD_UNIT") or obj.get("SYSLOG_IDENTIFIER") or "kernel"
            entries.append({
                "ts": ts,
                "time": ts_str,
                "level": _classify_line(msg, str(prio) if prio is not None else None),
                "unit": str(unit_name),
                "message": msg,
            })

        notice = ""
        if not entries and proc.stderr:
            notice = proc.stderr.strip()
        elif not entries:
            notice = (
                "No journal entries returned. If running as a non-root user, ensure `ob1` is in the "
                "`systemd-journal` / `adm` group (re-run `sudo /opt/Sentinel/deploy/install.sh`)."
            )
        return entries, notice

    def _read_log_file(self, rel_path: str, lines: int) -> tuple[list[dict[str, Any]], str]:
        full = os.path.abspath(os.path.join(LOG_ROOT, rel_path.lstrip("/")))
        if not full.startswith(LOG_ROOT + os.sep) or not os.path.isfile(full):
            return [], f"Log file not found: /var/log/{rel_path}"
        if not os.access(full, os.R_OK):
            return [], f"Permission denied reading /var/log/{rel_path} (add service user to `adm` group)."
        try:
            raw_lines = _tail_file_lines(full, lines)
        except OSError as exc:
            return [], str(exc)

        entries: list[dict[str, Any]] = []
        base_name = os.path.basename(full)
        for line in raw_lines:
            if not line.strip():
                continue
            ts = None
            ts_str = ""
            m = ISO_TS_RE.match(line)
            if m:
                ts_str = m.group(1)[:19].replace("T", " ")
                try:
                    ts = datetime.datetime.fromisoformat(m.group(1).replace("Z", "+00:00")).timestamp()
                except ValueError:
                    ts = None
            entries.append({
                "ts": ts,
                "time": ts_str or "-",
                "level": _classify_line(line),
                "unit": base_name,
                "message": line,
            })
        return entries, ""

    def _read_docker_logs(self, container_id: str, lines: int) -> tuple[list[dict[str, Any]], str]:
        res = self.docker.container_logs(container_id, tail=lines)
        if not res.get("ok"):
            return [], res.get("error", "Could not fetch Docker logs")
        entries: list[dict[str, Any]] = []
        for line in (res.get("logs") or "").splitlines():
            if not line.strip():
                continue
            ts = None
            ts_str = ""
            msg = line
            m = ISO_TS_RE.match(line)
            if m:
                raw_ts = m.group(1)
                ts_str = raw_ts[:19].replace("T", " ")
                msg = line[len(raw_ts):].strip()
                try:
                    # Trim fractional nanoseconds
                    clean = re.sub(r"(\.\d{6})\d+", r"\1", raw_ts).replace("Z", "+00:00")
                    ts = datetime.datetime.fromisoformat(clean).timestamp()
                except ValueError:
                    ts = None
            entries.append({
                "ts": ts,
                "time": ts_str or "-",
                "level": _classify_line(msg),
                "unit": container_id[:12],
                "message": msg,
            })
        return entries, ""
