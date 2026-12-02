"""HTTP/HTTPS Service Availability & Uptime Monitor with response time & outage history."""

from __future__ import annotations

import datetime
import json
import os
import secrets
import socket
import ssl
import time
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import urlparse


MAX_HEARTBEATS = 60
MAX_OUTAGES = 200


def _atomic_write_json(path: str, data: Any) -> None:
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
    os.replace(tmp, path)


def _check_tls_days(hostname: str, port: int = 443, timeout: float = 5.0) -> int | None:
    try:
        ctx = ssl.create_default_context()
        with socket.create_connection((hostname, port), timeout=timeout) as sock:
            with ctx.wrap_socket(sock, server_hostname=hostname) as ssock:
                cert = ssock.getpeercert()
        not_after = cert.get("notAfter")
        if not not_after:
            return None
        dt = datetime.datetime.strptime(not_after, "%b %d %H:%M:%S %Y %Z").replace(tzinfo=datetime.timezone.utc)
        delta = dt - datetime.datetime.now(datetime.timezone.utc)
        return max(0, int(delta.total_seconds() // 86400))
    except Exception:
        return None


def _probe_http(monitor: dict[str, Any]) -> dict[str, Any]:
    url = monitor["url"]
    method = monitor.get("method", "GET").upper()
    if method not in ("GET", "HEAD"):
        method = "GET"
    timeout = max(2.0, min(30.0, float(monitor.get("timeout", 8))))
    verify_tls = bool(monitor.get("verify_tls", True))
    expected_min = int(monitor.get("expected_min", 200))
    expected_max = int(monitor.get("expected_max", 399))

    parsed = urlparse(url)
    ctx = None
    if parsed.scheme == "https" and not verify_tls:
        ctx = ssl._create_unverified_context()

    req = urllib.request.Request(
        url,
        method=method,
        headers={"User-Agent": "Sentinel-Uptime/1.0"},
    )
    t0 = time.monotonic()
    status_code = 0
    error = ""
    ok = False

    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            status_code = getattr(resp, "status", resp.getcode()) or 200
            ok = expected_min <= status_code <= expected_max
            if not ok:
                error = f"Unexpected HTTP {status_code}"
    except urllib.error.HTTPError as exc:
        status_code = exc.code
        ok = expected_min <= status_code <= expected_max
        if not ok:
            error = f"HTTP {exc.code} {exc.reason}"
    except urllib.error.URLError as exc:
        error = str(exc.reason)
    except Exception as exc:
        error = str(exc)

    latency_ms = round((time.monotonic() - t0) * 1000.0, 1)

    tls_days = None
    if parsed.scheme == "https" and parsed.hostname and ok:
        tls_days = _check_tls_days(parsed.hostname, parsed.port or 443, timeout=min(4.0, timeout))

    return {
        "ts": int(time.time()),
        "ok": ok,
        "status_code": status_code,
        "latency_ms": latency_ms,
        "error": error[:180],
        "tls_days": tls_days,
    }


class UptimeManager:
    """Schedules HTTP/HTTPS availability probes, tracks latency & outage intervals."""

    def __init__(self, data_dir: str, self_port: int = 8095) -> None:
        self.data_dir = os.path.abspath(data_dir)
        self.monitors_path = os.path.join(self.data_dir, "uptime_monitors.json")
        self.history_path = os.path.join(self.data_dir, "uptime_history.json")
        self._monitors: list[dict[str, Any]] = []
        self._heartbeats: dict[str, list[dict[str, Any]]] = {}
        self._outages: list[dict[str, Any]] = []
        self._last_checked: dict[str, float] = {}
        self._load(self_port)

    def _load(self, self_port: int) -> None:
        if os.path.isfile(self.monitors_path):
            try:
                with open(self.monitors_path, "r", encoding="utf-8") as fh:
                    self._monitors = json.load(fh).get("monitors", [])
            except Exception:
                self._monitors = []
        else:
            # Seed with Sentinel's own local health endpoint so page has live data immediately
            self._monitors = [
                {
                    "id": "sentinel-local",
                    "name": "Sentinel Core API",
                    "url": f"http://127.0.0.1:{self_port}/api/health",
                    "method": "GET",
                    "interval": 30,
                    "timeout": 5,
                    "expected_min": 200,
                    "expected_max": 399,
                    "verify_tls": True,
                    "enabled": True,
                    "created_at": int(time.time()),
                }
            ]
            self._save_monitors()

        if os.path.isfile(self.history_path):
            try:
                with open(self.history_path, "r", encoding="utf-8") as fh:
                    raw = json.load(fh)
                self._heartbeats = raw.get("heartbeats", {})
                self._outages = raw.get("outages", [])
            except Exception:
                self._heartbeats = {}
                self._outages = []

    def _save_monitors(self) -> None:
        try:
            _atomic_write_json(self.monitors_path, {"monitors": self._monitors})
        except OSError:
            pass

    def _save_history(self) -> None:
        try:
            _atomic_write_json(
                self.history_path,
                {
                    "heartbeats": self._heartbeats,
                    "outages": self._outages[-MAX_OUTAGES:],
                },
            )
        except OSError:
            pass

    def _validate_monitor(self, payload: dict[str, Any], existing_id: str | None = None) -> dict[str, Any]:
        name = str(payload.get("name", "")).strip()
        url = str(payload.get("url", "")).strip()
        parsed = urlparse(url)
        if not name or len(name) > 80:
            raise ValueError("Monitor name must be 1–80 characters.")
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError("URL must start with http:// or https:// and include a valid host.")
        method = str(payload.get("method", "GET")).upper()
        if method not in ("GET", "HEAD"):
            method = "GET"
        interval = max(15, min(3600, int(payload.get("interval", 60))))
        timeout = max(2, min(30, int(payload.get("timeout", 8))))
        expected_min = max(100, min(599, int(payload.get("expected_min", 200))))
        expected_max = max(expected_min, min(599, int(payload.get("expected_max", 399))))
        return {
            "id": existing_id or f"mon-{secrets.token_hex(4)}",
            "name": name,
            "url": url,
            "method": method,
            "interval": interval,
            "timeout": timeout,
            "expected_min": expected_min,
            "expected_max": expected_max,
            "verify_tls": bool(payload.get("verify_tls", True)),
            "enabled": bool(payload.get("enabled", True)),
            "created_at": int(payload.get("created_at") or time.time()),
        }

    def add_monitor(self, payload: dict[str, Any]) -> dict[str, Any]:
        mon = self._validate_monitor(payload)
        self._monitors.append(mon)
        self._save_monitors()
        return mon

    def update_monitor(self, mon_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        for idx, m in enumerate(self._monitors):
            if m["id"] == mon_id:
                merged = {**m, **payload}
                updated = self._validate_monitor(merged, existing_id=mon_id)
                updated["created_at"] = m.get("created_at", updated["created_at"])
                self._monitors[idx] = updated
                self._save_monitors()
                return updated
        raise KeyError("Monitor not found")

    def delete_monitor(self, mon_id: str) -> bool:
        before = len(self._monitors)
        self._monitors = [m for m in self._monitors if m["id"] != mon_id]
        if len(self._monitors) < before:
            self._heartbeats.pop(mon_id, None)
            self._save_monitors()
            self._save_history()
            return True
        return False

    def check_due(self) -> list[dict[str, Any]]:
        """Run probes for any enabled monitor whose interval has elapsed."""
        now = time.monotonic()
        results: list[dict[str, Any]] = []
        for mon in list(self._monitors):
            if not mon.get("enabled", True):
                continue
            last = self._last_checked.get(mon["id"], 0.0)
            if last == 0.0 or (now - last) >= float(mon.get("interval", 60)):
                res = self.check_one(mon["id"])
                if res:
                    results.append(res)
        return results

    def check_one(self, mon_id: str) -> dict[str, Any] | None:
        mon = next((m for m in self._monitors if m["id"] == mon_id), None)
        if not mon:
            return None
        self._last_checked[mon_id] = time.monotonic()
        probe = _probe_http(mon)

        beats = self._heartbeats.setdefault(mon_id, [])
        beats.append(probe)
        if len(beats) > MAX_HEARTBEATS:
            del beats[:-MAX_HEARTBEATS]

        # Track outage intervals
        open_outage = next(
            (o for o in reversed(self._outages) if o["monitor_id"] == mon_id and o.get("ongoing")),
            None,
        )
        now_ts = probe["ts"]
        if not probe["ok"]:
            if open_outage is None:
                self._outages.append({
                    "id": f"out-{secrets.token_hex(4)}",
                    "monitor_id": mon_id,
                    "monitor_name": mon["name"],
                    "url": mon["url"],
                    "started_at": now_ts,
                    "ended_at": None,
                    "duration_sec": 0,
                    "reason": probe["error"] or f"HTTP {probe['status_code']}",
                    "status_code": probe["status_code"],
                    "ongoing": True,
                })
            else:
                open_outage["duration_sec"] = max(0, now_ts - open_outage["started_at"])
                open_outage["reason"] = probe["error"] or open_outage["reason"]
        elif open_outage is not None:
            open_outage["ended_at"] = now_ts
            open_outage["duration_sec"] = max(1, now_ts - open_outage["started_at"])
            open_outage["ongoing"] = False

        self._save_history()
        return probe

    def snapshot(self) -> dict[str, Any]:
        now_ts = int(time.time())
        items: list[dict[str, Any]] = []
        up_count = down_count = paused_count = 0
        latencies_all: list[float] = []

        for mon in self._monitors:
            mid = mon["id"]
            beats = self._heartbeats.get(mid, [])
            last = beats[-1] if beats else None
            if not mon.get("enabled", True):
                state = "paused"
                paused_count += 1
            elif last is None:
                state = "pending"
            elif last["ok"]:
                state = "up"
                up_count += 1
            else:
                state = "down"
                down_count += 1

            ok_beats = [b for b in beats if b.get("ok")]
            uptime_pct = round((len(ok_beats) / len(beats)) * 100.0, 2) if beats else 100.0
            lat_vals = [b["latency_ms"] for b in ok_beats if isinstance(b.get("latency_ms"), (int, float))]
            avg_ms = round(sum(lat_vals) / len(lat_vals), 1) if lat_vals else 0.0
            min_ms = round(min(lat_vals), 1) if lat_vals else 0.0
            max_ms = round(max(lat_vals), 1) if lat_vals else 0.0
            if last and last.get("ok"):
                latencies_all.append(last["latency_ms"])

            tls_days = None
            for b in reversed(beats):
                if b.get("tls_days") is not None:
                    tls_days = b["tls_days"]
                    break

            mon_outages = [o for o in self._outages if o["monitor_id"] == mid]
            items.append({
                **mon,
                "state": state,
                "last_check": last,
                "uptime_percent": uptime_pct,
                "avg_ms": avg_ms,
                "min_ms": min_ms,
                "max_ms": max_ms,
                "tls_days": tls_days,
                "outages_count": len(mon_outages),
                "heartbeats": beats[-45:],
            })

        outages_view: list[dict[str, Any]] = []
        for o in reversed(self._outages[-80:]):
            entry = dict(o)
            if entry.get("ongoing"):
                entry["duration_sec"] = max(0, now_ts - entry["started_at"])
            outages_view.append(entry)

        overall_avg_ms = round(sum(latencies_all) / len(latencies_all), 1) if latencies_all else 0.0
        return {
            "summary": {
                "total": len(self._monitors),
                "up": up_count,
                "down": down_count,
                "paused": paused_count,
                "avg_ms": overall_avg_ms,
                "ongoing_outages": sum(1 for o in outages_view if o.get("ongoing")),
            },
            "monitors": items,
            "outages": outages_view,
        }
