"""Configurable real-time Alert Engine for CPU, RAM, Disk, Thermals, Load, Docker & Uptime."""

from __future__ import annotations

import json
import os
import secrets
import threading
import time
import urllib.request
from typing import Any, Callable


METRIC_EVAL_INTERVAL_SEC = 5.0

DEFAULT_RULES = [
    {"id": "cpu_high", "name": "High CPU Usage", "metric": "cpu", "unit": "%", "warn": 80, "crit": 92, "sustain": 4, "cooldown_min": 10, "enabled": True},
    {"id": "mem_high", "name": "High Memory Usage", "metric": "memory", "unit": "%", "warn": 85, "crit": 95, "sustain": 4, "cooldown_min": 10, "enabled": True},
    {"id": "disk_high", "name": "Low Disk Space", "metric": "disk", "unit": "%", "warn": 85, "crit": 95, "sustain": 2, "cooldown_min": 60, "enabled": True},
    {"id": "temp_high", "name": "High Thermal Sensor", "metric": "thermal", "unit": "°C", "warn": 75, "crit": 85, "sustain": 4, "cooldown_min": 10, "enabled": True},
    {"id": "load_high", "name": "High Load Average (1m / core)", "metric": "load_per_core", "unit": "x", "warn": 1.5, "crit": 2.5, "sustain": 4, "cooldown_min": 10, "enabled": True},
    {"id": "uptime_down", "name": "HTTP/HTTPS Service Outage", "metric": "uptime", "unit": "", "warn": 1, "crit": 1, "sustain": 2, "cooldown_min": 10, "enabled": True},
    {"id": "tls_expiring", "name": "TLS Certificate Expiring", "metric": "tls_days", "unit": "days", "warn": 14, "crit": 5, "sustain": 1, "cooldown_min": 720, "enabled": True},
    {"id": "docker_unhealthy", "name": "Docker Container Unhealthy / Crashed", "metric": "docker", "unit": "", "warn": 1, "crit": 1, "sustain": 2, "cooldown_min": 10, "enabled": True},
    {"id": "backup_stale", "name": "Backup Stale / Missing", "metric": "backup", "unit": "", "warn": 1, "crit": 1, "sustain": 1, "cooldown_min": 360, "enabled": True},
]

HYSTERESIS_BY_METRIC: dict[str, float] = {
    "cpu": 3.0,
    "memory": 2.0,
    "thermal": 2.0,
    "load_per_core": 0.15,
    "disk": 1.0,
}

MAX_HISTORY = 250


def _fmt_duration(seconds: int) -> str:
    secs = max(1, int(seconds))
    if secs < 60:
        return f"{secs}s"
    mins, rem = divmod(secs, 60)
    if mins < 60:
        return f"{mins}m {rem}s" if rem else f"{mins}m"
    hrs, rem_m = divmod(mins, 60)
    return f"{hrs}h {rem_m}m" if rem_m else f"{hrs}h"


def _atomic_write_json(path: str, data: Any) -> None:
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
    os.replace(tmp, path)


def _send_webhook_sync(url: str, title: str, message: str, severity: str) -> tuple[bool, str]:
    if not url or not url.startswith(("http://", "https://")):
        return False, "Invalid webhook URL"
    color = 0xFF2E97 if severity == "critical" else (0xFBBF24 if severity == "warning" else 0x00D4FF)
    payload = {
        "content": f"**[SENTINEL {severity.upper()}]** {title} — {message}",
        "text": f"[SENTINEL {severity.upper()}] {title} — {message}",
        "embeds": [{"title": f"SENTINEL // {title}", "description": message, "color": color}],
        "sentinel": {"severity": severity, "title": title, "message": message, "ts": int(time.time())},
    }
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json", "User-Agent": "Sentinel-Alerts/1.0"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=6) as resp:
            return 200 <= resp.status < 300, f"HTTP {resp.status}"
    except Exception as exc:
        return False, str(exc)


class AlertsManager:
    """Evaluates telemetry, uptime, and Docker state against user-configurable rules."""

    def __init__(
        self,
        data_dir: str,
        notifier: Any = None,
        now_fn: Callable[[], float] | None = None,
    ) -> None:
        self.data_dir = os.path.abspath(data_dir)
        self.notifier = notifier
        self._now: Callable[[], float] = now_fn or time.time
        self._lock = threading.RLock()
        self.config_path = os.path.join(self.data_dir, "alerts_config.json")
        self.history_path = os.path.join(self.data_dir, "alerts_history.json")
        self._rules: list[dict[str, Any]] = [dict(r) for r in DEFAULT_RULES]
        self._webhook_url: str = ""
        self._active: dict[str, dict[str, Any]] = {}
        self._history: list[dict[str, Any]] = []
        self._breach_streaks: dict[str, int] = {}
        self._crit_streaks: dict[str, int] = {}
        self._clear_streaks: dict[str, int] = {}
        self._last_notified_ts: dict[str, int] = {}
        self._last_uptime_probe_ts: dict[str, int] = {}
        self._seen_running_containers: set[str] = set()
        self._load()

    def _load(self) -> None:
        if os.path.isfile(self.config_path):
            try:
                with open(self.config_path, "r", encoding="utf-8") as fh:
                    raw = json.load(fh)
                saved_rules = {r["id"]: r for r in raw.get("rules", []) if isinstance(r, dict) and "id" in r}
                self._rules = [{**d, **saved_rules.get(d["id"], {})} for d in DEFAULT_RULES]
                self._webhook_url = str(raw.get("webhook_url", "") or "")
            except Exception:
                pass
        else:
            self._save_config()

        if os.path.isfile(self.history_path):
            try:
                with open(self.history_path, "r", encoding="utf-8") as fh:
                    self._history = json.load(fh).get("history", [])[-MAX_HISTORY:]
            except Exception:
                self._history = []

    def _save_config(self) -> None:
        try:
            _atomic_write_json(self.config_path, {"rules": self._rules, "webhook_url": self._webhook_url})
        except OSError:
            pass

    def _save_history(self) -> None:
        try:
            _atomic_write_json(self.history_path, {"history": self._history[-MAX_HISTORY:]})
        except OSError:
            pass

    def _rule_map(self) -> dict[str, dict[str, Any]]:
        return {r["id"]: r for r in self._rules}

    def update_config(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            if "webhook_url" in payload:
                self._webhook_url = str(payload.get("webhook_url") or "").strip()
            if isinstance(payload.get("rules"), list):
                by_id = {r["id"]: r for r in payload["rules"] if isinstance(r, dict) and "id" in r}
                for rule in self._rules:
                    upd = by_id.get(rule["id"])
                    if not upd:
                        continue
                    if "enabled" in upd:
                        rule["enabled"] = bool(upd["enabled"])
                    if "warn" in upd and upd["warn"] is not None:
                        rule["warn"] = float(upd["warn"])
                    if "crit" in upd and upd["crit"] is not None:
                        rule["crit"] = float(upd["crit"])
                    if "sustain" in upd and upd["sustain"] is not None:
                        rule["sustain"] = max(1, min(60, int(upd["sustain"])))
                    if "cooldown_min" in upd and upd["cooldown_min"] is not None:
                        rule["cooldown_min"] = max(0, min(1440, int(upd["cooldown_min"])))
            self._save_config()
            return self.snapshot()

    def acknowledge(self, alert_key: str) -> bool:
        with self._lock:
            if alert_key in self._active:
                self._active[alert_key]["acknowledged"] = True
                self._active[alert_key]["ack_at"] = int(self._now())
                return True
            return False

    def clear_history(self) -> None:
        with self._lock:
            self._history = []
            self._save_history()

    def test_webhook(self, override_url: str | None = None) -> dict[str, Any]:
        with self._lock:
            url = (override_url if override_url is not None else self._webhook_url).strip()
        ok, detail = _send_webhook_sync(
            url,
            "Test Notification",
            "Sentinel Alert Engine webhook integration is working!",
            "info",
        )
        return {"ok": ok, "detail": detail}

    def _trigger(
        self,
        key: str,
        rule: dict[str, Any],
        severity: str,
        title: str,
        message: str,
        value: str,
    ) -> None:
        now = int(self._now())
        rule_id = rule["id"]
        cooldown_min = max(0, int(rule.get("cooldown_min", 10)))
        cooldown_sec = cooldown_min * 60
        last_global = self._last_notified_ts.get(key, 0)

        existing = self._active.get(key)
        if existing:
            prev_sev = existing["severity"]
            existing["message"] = message
            existing["value"] = value
            existing["last_seen"] = now
            existing["cooldown_min"] = cooldown_min

            # Severity escalation (warning -> critical): notify once per incident
            if severity == "critical" and prev_sev != "critical":
                existing["severity"] = "critical"
                if not existing.get("acknowledged") and not existing.get("critical_notified"):
                    self._notify_async_safe(f"Critical: {title}", message, "critical")
                    existing["notified"] = True
                    existing["critical_notified"] = True
                    existing["notify_count"] = int(existing.get("notify_count", 0)) + 1
                    existing["last_notified_at"] = now
                    self._last_notified_ts[key] = now
                    self._history.append({
                        **existing,
                        "status": "escalated",
                        "ts": now,
                    })
                    self._save_history()
                return

            if severity != prev_sev:
                existing["severity"] = severity

            if existing.get("acknowledged"):
                return

            last_sent = int(existing.get("last_notified_at") or last_global)
            if not existing.get("notified"):
                # Deferred initial notification while waiting out cooldown from a previous incident
                if cooldown_sec == 0 or last_sent == 0 or (now - last_sent) >= cooldown_sec:
                    dur_txt = _fmt_duration(max(1, now - existing["started_at"]))
                    self._notify_async_safe(title, f"{message} (active for {dur_txt})", existing["severity"])
                    existing["notified"] = True
                    existing["notify_count"] = int(existing.get("notify_count", 0)) + 1
                    existing["last_notified_at"] = now
                    if existing["severity"] == "critical":
                        existing["critical_notified"] = True
                    self._last_notified_ts[key] = now
                return

            # Ongoing reminder if condition persists beyond cooldown_min
            if cooldown_sec > 0 and (now - last_sent) >= cooldown_sec:
                dur_txt = _fmt_duration(max(1, now - existing["started_at"]))
                self._notify_async_safe(
                    f"Still Active: {title}",
                    f"{message} (ongoing for {dur_txt})",
                    existing["severity"],
                )
                existing["notify_count"] = int(existing.get("notify_count", 0)) + 1
                existing["last_notified_at"] = now
                self._last_notified_ts[key] = now
                self._history.append({
                    **existing,
                    "status": "reminder",
                    "ts": now,
                })
                self._save_history()
            return

        alert = {
            "key": key,
            "id": f"al-{secrets.token_hex(4)}",
            "rule_id": rule_id,
            "severity": severity,
            "title": title,
            "message": message,
            "value": value,
            "started_at": now,
            "last_seen": now,
            "acknowledged": False,
            "notified": False,
            "notify_count": 0,
            "last_notified_at": last_global or None,
            "critical_notified": False,
            "cooldown_min": cooldown_min,
        }
        self._active[key] = alert
        self._history.append({
            **alert,
            "status": "triggered",
            "ts": now,
        })
        self._save_history()

        cooldown_ok = (last_global == 0) or (cooldown_sec == 0) or ((now - last_global) >= cooldown_sec)
        if cooldown_ok:
            self._notify_async_safe(title, message, severity)
            alert["notified"] = True
            alert["notify_count"] = 1
            alert["last_notified_at"] = now
            if severity == "critical":
                alert["critical_notified"] = True
            self._last_notified_ts[key] = now

    def _resolve(self, key: str) -> None:
        existing = self._active.pop(key, None)
        self._breach_streaks.pop(key, None)
        self._crit_streaks.pop(key, None)
        self._clear_streaks.pop(key, None)
        if not existing:
            return
        now = int(self._now())
        dur = max(1, now - existing["started_at"])
        self._history.append({
            **existing,
            "status": "resolved",
            "resolved_at": now,
            "duration_sec": dur,
            "ts": now,
        })
        self._save_history()
        if existing.get("notified"):
            self._notify_async_safe(
                f"Resolved: {existing['title']}",
                f"Recovered after {_fmt_duration(dur)} ({existing['message']})",
                "resolved",
                event_kind="resolved",
            )

    def _notify_async_safe(self, title: str, message: str, severity: str, event_kind: str | None = None) -> None:
        ek = event_kind or ("critical" if severity == "critical" else "warning")
        if self.notifier is not None:
            try:
                self.notifier.notify(title, message, severity=severity, event_kind=ek)
            except Exception:
                pass
        if self._webhook_url:
            try:
                _send_webhook_sync(self._webhook_url, title, message, severity)
            except Exception:
                pass

    def _eval_condition(
        self,
        key: str,
        rule: dict[str, Any],
        is_breach: bool,
        severity: str,
        title: str,
        message: str,
        value: str,
        streak_override: int | None = None,
    ) -> None:
        """Evaluate a boolean condition rule (uptime, docker, backup) with sustain & cooldown."""
        if not rule.get("enabled", True):
            self._resolve(key)
            return
        sustain = max(1, int(rule.get("sustain", 1)))
        if is_breach:
            self._clear_streaks[key] = 0
            if streak_override is not None:
                streak = streak_override
            else:
                streak = self._breach_streaks.get(key, 0) + 1
            self._breach_streaks[key] = streak
            if streak >= sustain or key in self._active:
                self._trigger(key, rule, severity, title, message, value)
        else:
            self._resolve(key)

    def _eval_threshold(
        self,
        key: str,
        rule: dict[str, Any],
        val: float,
        title: str,
        msg_fmt: str,
        val_fmt: str,
        invert: bool = False,
    ) -> None:
        if not rule.get("enabled", True):
            self._resolve(key)
            return
        warn_t = float(rule["warn"])
        crit_t = float(rule["crit"])
        sustain = max(1, int(rule.get("sustain", 1)))
        metric = str(rule.get("metric", ""))

        base_hyst = 0.0 if invert else HYSTERESIS_BY_METRIC.get(metric, 0.0)
        hyst = min(base_hyst, max(0.0, warn_t * 0.25)) if base_hyst > 0 else 0.0
        recover_sustain = max(2, min(sustain, 3)) if (sustain >= 2 and not invert) else 1

        if invert:
            is_crit = val <= crit_t
            is_warn = val <= warn_t
            is_recovered = val > (warn_t + hyst)
            crit_hold = val <= (crit_t + hyst)
        else:
            is_crit = val >= crit_t
            is_warn = val >= warn_t
            is_recovered = val < (warn_t - hyst)
            crit_hold = val >= (crit_t - hyst)

        existing = self._active.get(key)
        if existing is None:
            if is_crit or is_warn:
                streak = self._breach_streaks.get(key, 0) + 1
                self._breach_streaks[key] = streak
                if is_crit:
                    self._crit_streaks[key] = self._crit_streaks.get(key, 0) + 1
                else:
                    self._crit_streaks[key] = 0
                if streak >= sustain:
                    sev = "critical" if self._crit_streaks.get(key, 0) >= sustain else "warning"
                    self._trigger(key, rule, sev, title, msg_fmt, val_fmt)
            else:
                self._breach_streaks.pop(key, None)
                self._crit_streaks.pop(key, None)
            return

        # Alert is currently active
        if is_crit:
            self._clear_streaks[key] = 0
            self._crit_streaks[key] = self._crit_streaks.get(key, 0) + 1
            sev = "critical" if (existing["severity"] == "critical" or self._crit_streaks[key] >= sustain) else "warning"
            self._trigger(key, rule, sev, title, msg_fmt, val_fmt)
        elif is_warn:
            self._clear_streaks[key] = 0
            self._crit_streaks[key] = 0
            sev = "critical" if (existing["severity"] == "critical" and crit_hold) else "warning"
            self._trigger(key, rule, sev, title, msg_fmt, val_fmt)
        elif not is_recovered:
            # Inside hysteresis deadband: keep incident active without resolving or firing reminders
            self._clear_streaks[key] = 0
            self._crit_streaks[key] = 0
            existing["message"] = msg_fmt
            existing["value"] = val_fmt
            existing["last_seen"] = int(self._now())
        else:
            self._crit_streaks[key] = 0
            clear = self._clear_streaks.get(key, 0) + 1
            self._clear_streaks[key] = clear
            if clear >= recover_sustain:
                self._resolve(key)

    def evaluate(
        self,
        metrics: dict[str, Any] | None = None,
        uptime_snap: dict[str, Any] | None = None,
        docker_snap: dict[str, Any] | None = None,
        backup_snap: dict[str, Any] | None = None,
    ) -> None:
        with self._lock:
            rmap = self._rule_map()

            if metrics:
                # CPU
                cpu_pct = float((metrics.get("cpu") or {}).get("percent", 0))
                self._eval_threshold(
                    "cpu_high", rmap["cpu_high"], cpu_pct,
                    "High CPU Utilization",
                    f"CPU usage reached {cpu_pct:.1f}%",
                    f"{cpu_pct:.1f}%",
                )

                # Memory
                mem_pct = float((metrics.get("memory") or {}).get("percent", 0))
                self._eval_threshold(
                    "mem_high", rmap["mem_high"], mem_pct,
                    "High Memory Utilization",
                    f"RAM usage reached {mem_pct:.1f}%",
                    f"{mem_pct:.1f}%",
                )

                # Load average per core
                cores = max(1, int((metrics.get("system") or {}).get("cpu_count", 1)))
                load_1m = float(((metrics.get("system") or {}).get("loadavg") or {}).get("1m", 0))
                ratio = round(load_1m / cores, 2)
                self._eval_threshold(
                    "load_high", rmap["load_high"], ratio,
                    "High System Load",
                    f"1m load is {load_1m:.2f} ({ratio:.2f}x per core across {cores} cores)",
                    f"{load_1m:.2f}",
                )

                # Disks
                active_disk_keys: set[str] = set()
                for d in metrics.get("disks") or []:
                    mp = d.get("mountpoint", "/")
                    pct = float(d.get("percent", 0))
                    k = f"disk:{mp}"
                    active_disk_keys.add(k)
                    self._eval_threshold(
                        k, rmap["disk_high"], pct,
                        f"Disk Almost Full ({mp})",
                        f"Filesystem {mp} ({d.get('device', '')}) is {pct:.1f}% full",
                        f"{pct:.1f}%",
                    )
                for k in [ak for ak in list(self._active) if ak.startswith("disk:") and ak not in active_disk_keys]:
                    self._resolve(k)

                # Thermals
                active_temp_keys: set[str] = set()
                for t in metrics.get("thermals") or []:
                    tid = t.get("id", "sensor")
                    tc = float(t.get("temp_c", 0))
                    k = f"temp:{tid}"
                    active_temp_keys.add(k)
                    self._eval_threshold(
                        k, rmap["temp_high"], tc,
                        f"High Temperature ({t.get('label', tid)})",
                        f"Thermal sensor {t.get('label', tid)} is at {tc:.1f}°C",
                        f"{tc:.1f}°C",
                    )
                for k in [ak for ak in list(self._active) if ak.startswith("temp:") and ak not in active_temp_keys]:
                    self._resolve(k)

            if uptime_snap:
                up_rule = rmap["uptime_down"]
                tls_rule = rmap["tls_expiring"]
                seen_up: set[str] = set()
                seen_tls: set[str] = set()
                for mon in uptime_snap.get("monitors") or []:
                    mid = mon["id"]
                    uk = f"uptime:{mid}"
                    tk = f"tls:{mid}"
                    seen_up.add(uk)
                    seen_tls.add(tk)

                    is_down = bool(mon.get("enabled", True) and mon.get("state") == "down")
                    err = (mon.get("last_check") or {}).get("error") or "Service unreachable"
                    beats = mon.get("heartbeats")
                    fail_streak: int | None = None
                    if isinstance(beats, list) and beats:
                        cnt = 0
                        for b in reversed(beats):
                            if not b.get("ok"):
                                cnt += 1
                            else:
                                break
                        fail_streak = cnt
                    elif is_down:
                        probe_ts = int((mon.get("last_check") or {}).get("ts") or 0)
                        prev_ts = self._last_uptime_probe_ts.get(uk, -1)
                        if probe_ts > 0 and probe_ts == prev_ts:
                            fail_streak = self._breach_streaks.get(uk, 1)
                        elif probe_ts > 0:
                            self._last_uptime_probe_ts[uk] = probe_ts

                    self._eval_condition(
                        uk,
                        up_rule,
                        is_down,
                        "critical",
                        f"Service Down: {mon['name']}",
                        f"{mon['url']} failed probe ({err})",
                        "DOWN",
                        streak_override=fail_streak,
                    )

                    tls_days = mon.get("tls_days")
                    if tls_days is not None and mon.get("enabled", True):
                        self._eval_threshold(
                            tk, tls_rule, float(tls_days),
                            f"TLS Certificate Expiring: {mon['name']}",
                            f"{mon['url']} TLS cert expires in {tls_days} days",
                            f"{tls_days}d",
                            invert=True,
                        )
                    else:
                        self._resolve(tk)

                for k in [ak for ak in list(self._active) if ak.startswith("uptime:") and ak not in seen_up]:
                    self._resolve(k)
                for k in [ak for ak in list(self._active) if ak.startswith("tls:") and ak not in seen_tls]:
                    self._resolve(k)

            if docker_snap and docker_snap.get("available"):
                dk_rule = rmap["docker_unhealthy"]
                seen_dk: set[str] = set()
                # Exit codes that represent a normal/graceful stop (0 = clean, 143 = SIGTERM, 130 = SIGINT)
                clean_exit_codes = {None, 0, 130, 143}
                for c in docker_snap.get("containers") or []:
                    cid = c["short_id"]
                    name = c["name"]
                    state = str(c.get("state", "")).lower()
                    health = str(c.get("health", "")).lower()
                    exit_code = c.get("exit_code")
                    oom_killed = bool(c.get("oom_killed", False))
                    state_error = str(c.get("state_error") or "")
                    restart_policy = str(c.get("restart_policy") or "").lower()
                    manually_stopped = bool(c.get("manually_stopped", False))
                    k = f"docker:{cid}"
                    seen_dk.add(k)

                    if state == "running":
                        self._seen_running_containers.add(cid)

                    # Only evaluate Docker health checks while the container is actually running;
                    # Docker retains stale Health.Status="unhealthy" on cleanly stopped containers.
                    if state == "running" and health == "unhealthy":
                        self._eval_condition(
                            k, dk_rule, True, "critical",
                            f"Container Unhealthy: {name}",
                            f"Docker container {name} ({cid}) is reporting unhealthy",
                            "unhealthy",
                        )
                    elif state == "dead":
                        self._eval_condition(
                            k, dk_rule, True, "critical",
                            f"Container Dead: {name}",
                            f"Docker container {name} ({cid}) is in dead state" + (f" ({state_error})" if state_error else ""),
                            "dead",
                        )
                    elif cid in self._seen_running_containers and state == "exited":
                        # Containers with 'always'/'unless-stopped' only remain in 'exited' when manually stopped
                        auto_restart_manual = restart_policy in ("always", "unless-stopped") and not oom_killed and not state_error
                        is_clean_stop = manually_stopped or auto_restart_manual or (exit_code in clean_exit_codes and not oom_killed and not state_error)
                        if is_clean_stop:
                            self._seen_running_containers.discard(cid)
                            self._resolve(k)
                        elif oom_killed:
                            self._eval_condition(
                                k, dk_rule, True, "critical",
                                f"Container OOM Killed: {name}",
                                f"Container {name} ({cid}) was killed by Out-Of-Memory killer (exit {exit_code})",
                                "OOMKilled",
                            )
                        else:
                            self._eval_condition(
                                k, dk_rule, True, "warning",
                                f"Container Crashed: {name}",
                                f"Container {name} ({cid}) exited unexpectedly with code {exit_code}",
                                f"exit {exit_code}",
                            )
                    else:
                        self._resolve(k)

                for k in [ak for ak in list(self._active) if ak.startswith("docker:") and ak not in seen_dk]:
                    self._resolve(k)

            if backup_snap and "backup_stale" in rmap:
                bk_rule = rmap["backup_stale"]
                seen_bk: set[str] = set()
                for j in backup_snap.get("jobs") or []:
                    jid = j["id"]
                    k = f"backup:{jid}"
                    seen_bk.add(k)
                    if not j.get("enabled", True):
                        self._resolve(k)
                        continue
                    st = j.get("status", "")
                    is_bad = st in ("stale", "missing", "error")
                    sev = "critical" if st in ("missing", "error") else "warning"
                    detail = j.get("error") or (
                        f"Last backup {j.get('age_hours')}h ago (max {j.get('max_age_hours')}h)"
                        if j.get("age_hours") is not None
                        else "No backup archive found"
                    )
                    self._eval_condition(
                        k, bk_rule, is_bad, sev,
                        f"Backup Issue: {j['name']}",
                        detail,
                        st.upper(),
                    )
                for k in [ak for ak in list(self._active) if ak.startswith("backup:") and ak not in seen_bk]:
                    self._resolve(k)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            now = int(self._now())
            active_list = []
            for a in sorted(
                self._active.values(),
                key=lambda item: (0 if item["severity"] == "critical" else 1, -item["started_at"]),
            ):
                item = dict(a)
                cooldown_sec = max(0, int(item.get("cooldown_min", 0))) * 60
                last_sent = int(item.get("last_notified_at") or self._last_notified_ts.get(item["key"], 0))
                if cooldown_sec > 0 and last_sent > 0 and not item.get("acknowledged"):
                    item["next_notify_in_sec"] = max(0, (last_sent + cooldown_sec) - now)
                else:
                    item["next_notify_in_sec"] = None
                active_list.append(item)

            crit_n = sum(1 for a in active_list if a["severity"] == "critical")
            warn_n = sum(1 for a in active_list if a["severity"] == "warning")
            unack_n = sum(1 for a in active_list if not a.get("acknowledged"))
            return {
                "summary": {
                    "active": len(active_list),
                    "critical": crit_n,
                    "warning": warn_n,
                    "unacknowledged": unack_n,
                    "history_count": len(self._history),
                },
                "eval_interval_sec": METRIC_EVAL_INTERVAL_SEC,
                "active": active_list,
                "history": list(reversed(self._history[-100:])),
                "rules": [dict(r) for r in self._rules],
                "webhook_url": self._webhook_url,
            }
