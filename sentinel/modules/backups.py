"""Backup Monitoring for Local Archives, Rclone Remotes (e.g. Google Drive), Crons & Timers."""

from __future__ import annotations

import datetime
import json
import os
import re
import secrets
import shutil
import subprocess
import time
from typing import Any

from ..paths import DataLayout, atomic_write_json


def _atomic_write_json(path: str, data: Any) -> None:
    atomic_write_json(path, data)


def _read_text(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


def _parse_iso_ts(raw: str | None) -> int:
    if not raw:
        return 0
    s = re.sub(r"(\.\d{6})\d+", r"\1", raw.strip()).replace("Z", "+00:00")
    try:
        return int(datetime.datetime.fromisoformat(s).timestamp())
    except ValueError:
        return 0


def _scan_local_dir(path: str, pattern: str = "") -> tuple[list[dict[str, Any]], str]:
    if not os.path.isdir(path):
        return [], f"Directory not found: {path}"
    if not os.access(path, os.R_OK):
        return [], f"Permission denied reading {path}"
    files: list[dict[str, Any]] = []
    pat_l = pattern.strip().lower()
    try:
        for entry in os.listdir(path):
            full = os.path.join(path, entry)
            if not os.path.isfile(full):
                continue
            if pat_l and pat_l not in entry.lower():
                continue
            try:
                st = os.stat(full)
            except OSError:
                continue
            files.append({
                "name": entry,
                "size": st.st_size,
                "mtime": int(st.st_mtime),
                "time_str": datetime.datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M"),
            })
    except OSError as exc:
        return [], str(exc)

    files.sort(key=lambda f: f["mtime"], reverse=True)
    return files, ""


def _scan_rclone_remote(remote: str, config_path: str = "", pattern: str = "") -> tuple[list[dict[str, Any]], str]:
    rclone_bin = shutil.which("rclone")
    if not rclone_bin:
        return [], "rclone binary not installed"
    cmd = [
        rclone_bin,
        "lsjson",
        "--files-only",
        "--contimeout", "15s",
        "--timeout", "30s",
        "--low-level-retries", "8",
        "--retries", "3",
        "--tpslimit", "2",
    ]
    if config_path and os.path.isfile(config_path):
        cmd.extend(["--config", config_path])
    cmd.append(remote)
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=75)
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout).strip().splitlines()[-1] if (proc.stderr or proc.stdout).strip() else "rclone failed"
            return [], err[:180]
        raw = json.loads(proc.stdout or "[]")
    except subprocess.TimeoutExpired:
        return [], "rclone timed out contacting remote"
    except Exception as exc:
        return [], str(exc)

    pat_l = pattern.strip().lower()
    files: list[dict[str, Any]] = []
    for item in raw:
        name = item.get("Name", "")
        if pat_l and pat_l not in name.lower():
            continue
        ts = _parse_iso_ts(item.get("ModTime"))
        files.append({
            "name": name,
            "size": int(item.get("Size") or 0),
            "mtime": ts,
            "time_str": datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M") if ts else "-",
        })
    files.sort(key=lambda f: f["mtime"], reverse=True)
    return files, ""


def _discover_backup_schedules() -> list[dict[str, str]]:
    found: list[dict[str, str]] = []
    # Check custom scripts in /usr/local/bin
    if os.path.isdir("/usr/local/bin"):
        for fname in sorted(os.listdir("/usr/local/bin")):
            if "backup" in fname.lower():
                found.append({"kind": "script", "name": f"/usr/local/bin/{fname}", "schedule": "Script detected"})

    # Check user & system crons mentioning backup
    cron_sources = [("/etc/crontab", "/etc/crontab")]
    if os.path.isdir("/etc/cron.d"):
        for f in sorted(os.listdir("/etc/cron.d")):
            if not f.startswith("."):
                cron_sources.append((f"/etc/cron.d/{f}", os.path.join("/etc/cron.d", f)))
    for label, p in cron_sources:
        for line in _read_text(p).splitlines():
            s = line.strip()
            if s and not s.startswith("#") and any(k in s.lower() for k in ("backup", "rclone", "restic", "borg", "rsync")):
                found.append({"kind": "cron", "name": label, "schedule": s[:120]})

    # User crontab
    try:
        out = subprocess.check_output(["crontab", "-l"], stderr=subprocess.DEVNULL, text=True, timeout=3)
        for line in out.splitlines():
            s = line.strip()
            if s and not s.startswith("#") and any(k in s.lower() for k in ("backup", "rclone", "restic", "borg", "rsync")):
                found.append({"kind": "crontab", "name": "User crontab", "schedule": s[:120]})
    except Exception:
        pass

    return found


class BackupsManager:
    """Tracks local & rclone remote backup freshness, retention, storage size & alerts."""

    def __init__(self, data_dir: str) -> None:
        self.data_dir = os.path.abspath(data_dir)
        self.config_path = DataLayout(self.data_dir).config_file("backups.json")
        self._jobs: list[dict[str, Any]] = []
        self._last_scan_ts = 0.0
        self._last_rclone_scan_ts = 0.0
        self._cached_by_id: dict[str, dict[str, Any]] = {}
        self._cached_results: list[dict[str, Any]] = []
        self._load()

    def _load(self) -> None:
        if os.path.isfile(self.config_path):
            try:
                with open(self.config_path, "r", encoding="utf-8") as fh:
                    self._jobs = json.load(fh).get("jobs", [])
                return
            except Exception:
                self._jobs = []

        # Auto-seed detected host backup targets on first run
        self._jobs = []
        vw_script = _read_text("/usr/local/bin/backup-vaultwarden.sh")
        if vw_script:
            rem_m = re.search(r'REMOTE="([^"]+)"', vw_script)
            cfg_m = re.search(r'RCLONE_CONFIG="([^"]+)"', vw_script)
            remote = rem_m.group(1) if rem_m else "gdrive-crypt:"
            rcfg = cfg_m.group(1) if cfg_m else "/home/ob1/.config/rclone/rclone.conf"
            self._jobs.append({
                "id": "vaultwarden-gdrive",
                "name": "Vaultwarden (Google Drive)",
                "type": "rclone",
                "target": remote,
                "rclone_config": rcfg,
                "pattern": "vaultwarden",
                "max_age_hours": 36,
                "enabled": True,
            })

        if os.path.isdir("/var/backups"):
            self._jobs.append({
                "id": "system-var-backups",
                "name": "System /var/backups",
                "type": "local",
                "target": "/var/backups",
                "rclone_config": "",
                "pattern": "",
                "max_age_hours": 168,
                "enabled": True,
            })

        self._save()

    def _save(self) -> None:
        try:
            _atomic_write_json(self.config_path, {"jobs": self._jobs})
        except OSError:
            pass

    def add_job(self, payload: dict[str, Any]) -> dict[str, Any]:
        name = str(payload.get("name", "")).strip()
        jtype = str(payload.get("type", "local")).strip().lower()
        target = str(payload.get("target", "")).strip()
        if not name or len(name) > 80:
            raise ValueError("Job name must be 1–80 characters.")
        if jtype not in ("local", "rclone"):
            raise ValueError("Type must be 'local' or 'rclone'.")
        if not target:
            raise ValueError("Target path or rclone remote is required.")
        job = {
            "id": f"bk-{secrets.token_hex(4)}",
            "name": name,
            "type": jtype,
            "target": target,
            "rclone_config": str(payload.get("rclone_config", "")).strip(),
            "pattern": str(payload.get("pattern", "")).strip(),
            "max_age_hours": max(1, min(8760, int(payload.get("max_age_hours", 48)))),
            "enabled": True,
        }
        self._jobs.append(job)
        self._save()
        self._last_scan_ts = 0.0
        self._last_rclone_scan_ts = 0.0
        return job

    def delete_job(self, job_id: str) -> bool:
        before = len(self._jobs)
        self._jobs = [j for j in self._jobs if j["id"] != job_id]
        if len(self._jobs) < before:
            self._save()
            self._last_scan_ts = 0.0
            self._last_rclone_scan_ts = 0.0
            self._cached_by_id.pop(job_id, None)
            return True
        return False

    def scan_all(self, include_rclone: bool = True) -> list[dict[str, Any]]:
        now = int(time.time())
        results: list[dict[str, Any]] = []
        rclone_scanned = 0
        for job in self._jobs:
            jid = job["id"]
            if job["type"] == "rclone":
                if not include_rclone and jid in self._cached_by_id:
                    cached = dict(self._cached_by_id[jid])
                    latest = cached.get("latest")
                    if latest and latest.get("mtime"):
                        age_h = round((now - latest["mtime"]) / 3600.0, 1)
                        cached["age_hours"] = age_h
                        if not cached.get("error"):
                            cached["status"] = "stale" if age_h > float(job.get("max_age_hours", 48)) else "healthy"
                    results.append(cached)
                    continue
                if rclone_scanned > 0:
                    time.sleep(1.5)
                files, err = _scan_rclone_remote(job["target"], job.get("rclone_config", ""), job.get("pattern", ""))
                rclone_scanned += 1
            else:
                files, err = _scan_local_dir(job["target"], job.get("pattern", ""))

            total_size = sum(f["size"] for f in files)
            latest = files[0] if files else None
            age_hours = round((now - latest["mtime"]) / 3600.0, 1) if (latest and latest["mtime"]) else None
            max_age = float(job.get("max_age_hours", 48))

            if err:
                status = "error"
            elif latest is None:
                status = "missing"
            elif age_hours is not None and age_hours > max_age:
                status = "stale"
            else:
                status = "healthy"

            entry = {
                **job,
                "status": status,
                "error": err,
                "file_count": len(files),
                "total_size": total_size,
                "latest": latest,
                "age_hours": age_hours,
                "recent_files": files[:15],
            }
            self._cached_by_id[jid] = entry
            results.append(entry)

        self._cached_results = results
        now_mono = time.monotonic()
        self._last_scan_ts = now_mono
        if include_rclone and rclone_scanned > 0:
            self._last_rclone_scan_ts = now_mono
        return results

    def snapshot(self, force: bool = False) -> dict[str, Any]:
        now_mono = time.monotonic()
        rclone_due = force or self._last_rclone_scan_ts == 0.0 or (now_mono - self._last_rclone_scan_ts) > 1800
        local_due = force or not self._cached_results or (now_mono - self._last_scan_ts) > 120
        if local_due or rclone_due:
            self.scan_all(include_rclone=rclone_due)
        jobs = self._cached_results
        healthy = sum(1 for j in jobs if j["status"] == "healthy")
        stale = sum(1 for j in jobs if j["status"] == "stale")
        problem = sum(1 for j in jobs if j["status"] in ("missing", "error"))
        total_bytes = sum(j["total_size"] for j in jobs)
        return {
            "summary": {
                "total": len(jobs),
                "healthy": healthy,
                "stale": stale,
                "problem": problem,
                "total_size": total_bytes,
            },
            "jobs": jobs,
            "schedules": _discover_backup_schedules(),
        }
