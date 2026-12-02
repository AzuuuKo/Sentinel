"""Electricity Consumption Monitor, Real-History Cost Calculator & Evolution Tracker."""

from __future__ import annotations

import collections
import datetime
import json
import os
import time
from typing import Any


RAPL_ENERGY_PATH = "/sys/class/powercap/intel-rapl:0/energy_uj"
RAPL_MAX_PATH = "/sys/class/powercap/intel-rapl:0/max_energy_range_uj"


def _atomic_write_json(path: str, data: Any) -> None:
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
    os.replace(tmp, path)


def _read_int(path: str) -> int | None:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return int(fh.read().strip())
    except (OSError, ValueError):
        return None


def _fmt_span(seconds: float) -> str:
    s = max(0, int(seconds))
    if s >= 86400:
        return f"{s / 86400.0:.1f}d"
    if s >= 3600:
        return f"{s / 3600.0:.1f}h"
    if s >= 60:
        return f"{s // 60}m"
    return f"{s}s"


def _bucket_seconds(b: dict[str, Any]) -> float:
    if isinstance(b.get("seconds"), (int, float)) and b["seconds"] > 0:
        return float(b["seconds"])
    # Backward compatibility for buckets saved before `seconds` was tracked
    samples = int(b.get("samples") or 0)
    kwh = float(b.get("kwh") or 0.0)
    w_sum = float(b.get("watts_sum") or 0.0)
    if samples > 0 and w_sum > 0 and kwh > 0:
        avg_w = w_sum / samples
        return max(1.0, (kwh / (avg_w / 1000.0)) * 3600.0)
    return float(samples) * 1.5


class PowerManager:
    """Tracks live power draw, persists up to 366d real history, and computes real/extrapolated costs."""

    def __init__(self, data_dir: str) -> None:
        self.data_dir = os.path.abspath(data_dir)
        self.config_path = os.path.join(self.data_dir, "power_config.json")
        self.history_path = os.path.join(self.data_dir, "power_history.json")

        self._config: dict[str, Any] = {
            "currency": "€",
            "price_kwh": 0.2016,       # France EDF TRV Base default (€/kWh)
            "dual_tariff": False,
            "offpeak_price_kwh": 0.1635,
            "offpeak_start": 22,       # 22:00
            "offpeak_end": 6,          # 06:00
            "idle_watts": 32.0,        # HP Xeon E3-1225 v5 + drives idle wall draw
            "max_watts": 115.0,        # Full CPU + disk load wall draw
            "rapl_overhead_watts": 22.0,
            "psu_efficiency": 88.0,    # %
            "co2_g_kwh": 50.0,         # g CO2 / kWh
        }

        self._live_series: collections.deque[dict[str, Any]] = collections.deque(maxlen=90)
        # Keyed by "YYYY-MM-DD HH" -> {watts_sum, samples, seconds, kwh, cost, max_w}
        self._hourly: dict[str, dict[str, Any]] = {}
        # Keyed by "YYYY-MM-DD" -> {watts_sum, samples, seconds, kwh, cost, max_w}
        self._daily: dict[str, dict[str, Any]] = {}

        self._last_sample_ts = time.monotonic()
        self._last_save_ts = time.monotonic()
        self._last_rapl_uj = _read_int(RAPL_ENERGY_PATH)
        self._rapl_max_uj = _read_int(RAPL_MAX_PATH) or 262_143_288_509
        self._current_watts = self._config["idle_watts"]
        self._source = "rapl" if self._last_rapl_uj is not None else "model"

        self._load()

    def _load(self) -> None:
        if os.path.isfile(self.config_path):
            try:
                with open(self.config_path, "r", encoding="utf-8") as fh:
                    saved = json.load(fh)
                if isinstance(saved, dict):
                    self._config.update(saved)
            except Exception:
                pass
        else:
            self._save_config()

        if os.path.isfile(self.history_path):
            try:
                with open(self.history_path, "r", encoding="utf-8") as fh:
                    raw = json.load(fh)
                self._hourly = raw.get("hourly", {}) if isinstance(raw.get("hourly"), dict) else {}
                self._daily = raw.get("daily", {}) if isinstance(raw.get("daily"), dict) else {}
            except Exception:
                self._hourly = {}
                self._daily = {}

    def _save_config(self) -> None:
        try:
            _atomic_write_json(self.config_path, self._config)
        except OSError:
            pass

    def _save_history(self) -> None:
        # Keep last 72 hours & full 366 days of real metered history!
        h_keys = sorted(self._hourly.keys())[-72:]
        d_keys = sorted(self._daily.keys())[-366:]
        self._hourly = {k: self._hourly[k] for k in h_keys}
        self._daily = {k: self._daily[k] for k in d_keys}
        try:
            _atomic_write_json(
                self.history_path,
                {"hourly": self._hourly, "daily": self._daily},
            )
        except OSError:
            pass

    def _is_offpeak(self, dt: datetime.datetime | None = None) -> bool:
        if not self._config.get("dual_tariff"):
            return False
        now = dt or datetime.datetime.now()
        h = now.hour
        start = int(self._config.get("offpeak_start", 22)) % 24
        end = int(self._config.get("offpeak_end", 6)) % 24
        if start == end:
            return False
        if start > end:
            return h >= start or h < end
        return start <= h < end

    def _active_price_kwh(self, dt: datetime.datetime | None = None) -> float:
        if self._is_offpeak(dt):
            return float(self._config.get("offpeak_price_kwh", self._config["price_kwh"]))
        return float(self._config.get("price_kwh", 0.2016))

    def _blended_daily_price_kwh(self) -> float:
        base = float(self._config.get("price_kwh", 0.2016))
        if not self._config.get("dual_tariff"):
            return base
        off = float(self._config.get("offpeak_price_kwh", base))
        start = int(self._config.get("offpeak_start", 22)) % 24
        end = int(self._config.get("offpeak_end", 6)) % 24
        off_hours = (24 - start + end) if start > end else max(0, end - start)
        off_ratio = max(0.0, min(1.0, off_hours / 24.0))
        return off * off_ratio + base * (1.0 - off_ratio)

    def record_sample(self, metrics: dict[str, Any] | None) -> None:
        """Called every ~1.5s from the telemetry loop to measure Watts & integrate real kWh/cost."""
        now_mono = time.monotonic()
        dt_sec = max(0.1, min(30.0, now_mono - self._last_sample_ts))
        self._last_sample_ts = now_mono

        cpu_pct = float(((metrics or {}).get("cpu") or {}).get("percent", 0.0))
        disk_io = (metrics or {}).get("disk_io") or {}
        disk_mb_s = (float(disk_io.get("read_rate", 0.0)) + float(disk_io.get("write_rate", 0.0))) / (1024 * 1024)

        eff = max(0.5, min(1.0, float(self._config.get("psu_efficiency", 88.0)) / 100.0))
        watts = None

        cur_rapl = _read_int(RAPL_ENERGY_PATH)
        if cur_rapl is not None and self._last_rapl_uj is not None:
            delta_uj = cur_rapl - self._last_rapl_uj
            if delta_uj < 0:
                delta_uj += self._rapl_max_uj
            cpu_pkg_w = (delta_uj / 1_000_000.0) / dt_sec
            if 0.1 <= cpu_pkg_w <= 500.0:
                overhead = float(self._config.get("rapl_overhead_watts", 22.0))
                watts = (cpu_pkg_w + overhead) / eff
                self._source = "rapl"
        self._last_rapl_uj = cur_rapl

        if watts is None:
            idle_w = max(1.0, float(self._config.get("idle_watts", 32.0)))
            max_w = max(idle_w + 1.0, float(self._config.get("max_watts", 115.0)))
            load_frac = max(0.0, min(1.0, cpu_pct / 100.0))
            curved = load_frac ** 0.85
            disk_extra = min(8.0, disk_mb_s * 0.12)
            watts = idle_w + (max_w - idle_w) * curved + disk_extra
            self._source = "model"

        watts = round(max(1.0, watts), 1)
        self._current_watts = watts

        now_dt = datetime.datetime.now()
        price = self._active_price_kwh(now_dt)
        delta_kwh = (watts / 1000.0) * (dt_sec / 3600.0)
        delta_cost = delta_kwh * price

        self._live_series.append({
            "t": int(time.time()),
            "label": now_dt.strftime("%H:%M:%S"),
            "watts": watts,
            "cpu": round(cpu_pct, 1),
        })

        h_key = now_dt.strftime("%Y-%m-%d %H")
        hb = self._hourly.setdefault(h_key, {"watts_sum": 0.0, "samples": 0, "seconds": 0.0, "kwh": 0.0, "cost": 0.0, "max_w": 0.0})
        hb["watts_sum"] += watts
        hb["samples"] += 1
        hb["seconds"] = _bucket_seconds(hb) + dt_sec if "seconds" not in hb else hb["seconds"] + dt_sec
        hb["kwh"] += delta_kwh
        hb["cost"] += delta_cost
        hb["max_w"] = max(hb["max_w"], watts)

        d_key = now_dt.strftime("%Y-%m-%d")
        db = self._daily.setdefault(d_key, {"watts_sum": 0.0, "samples": 0, "seconds": 0.0, "kwh": 0.0, "cost": 0.0, "max_w": 0.0})
        db["watts_sum"] += watts
        db["samples"] += 1
        db["seconds"] = _bucket_seconds(db) + dt_sec if "seconds" not in db else db["seconds"] + dt_sec
        db["kwh"] += delta_kwh
        db["cost"] += delta_cost
        db["max_w"] = max(db["max_w"], watts)

        if (now_mono - self._last_save_ts) >= 45.0:
            self._save_history()
            self._last_save_ts = now_mono

    def update_config(self, payload: dict[str, Any]) -> dict[str, Any]:
        c = self._config
        if "currency" in payload:
            cur = str(payload["currency"]).strip()[:6]
            if cur:
                c["currency"] = cur
        for key, lo, hi in (
            ("price_kwh", 0.0, 10.0),
            ("offpeak_price_kwh", 0.0, 10.0),
            ("idle_watts", 1.0, 2000.0),
            ("max_watts", 2.0, 5000.0),
            ("rapl_overhead_watts", 0.0, 1000.0),
            ("psu_efficiency", 50.0, 100.0),
            ("co2_g_kwh", 0.0, 2000.0),
        ):
            if key in payload:
                try:
                    c[key] = round(max(lo, min(hi, float(payload[key]))), 4)
                except (TypeError, ValueError):
                    pass
        if c["max_watts"] <= c["idle_watts"]:
            c["max_watts"] = round(c["idle_watts"] + 10.0, 1)
        if "dual_tariff" in payload:
            c["dual_tariff"] = bool(payload["dual_tariff"])
        if "offpeak_start" in payload:
            c["offpeak_start"] = int(payload["offpeak_start"]) % 24
        if "offpeak_end" in payload:
            c["offpeak_end"] = int(payload["offpeak_end"]) % 24

        self._save_config()
        return self.snapshot()

    def _compute_period(
        self,
        buckets: list[dict[str, Any]],
        target_days: float,
        fallback_watts: float,
        blended_price: float,
        co2_g_kwh: float,
    ) -> dict[str, Any]:
        """Compute cost/kWh from real recorded history first, extrapolating only the unmeasured remainder."""
        target_sec = target_days * 86400.0
        actual_sec = sum(_bucket_seconds(b) for b in buckets)
        actual_kwh = sum(float(b.get("kwh") or 0.0) for b in buckets)
        actual_cost = sum(float(b.get("cost") or 0.0) for b in buckets)

        if actual_sec <= 0.0:
            # Cold start fallback before first sample integrates
            est_kwh = (fallback_watts / 1000.0) * 24.0 * target_days
            est_cost = est_kwh * blended_price
            return {
                "kwh": round(est_kwh, 3 if target_days < 2 else 2),
                "cost": round(est_cost, 2),
                "co2_kg": round((est_kwh * co2_g_kwh) / 1000.0, 2),
                "actual_kwh": 0.0,
                "actual_cost": 0.0,
                "actual_seconds": 0,
                "coverage_pct": 0.0,
                "mode": "estimated",
                "basis": "Live estimate (no history yet)",
            }

        coverage_pct = round(min(100.0, (actual_sec / target_sec) * 100.0), 1)
        if actual_sec >= target_sec * 0.95:
            # We have real metered history covering the full period!
            total_kwh = actual_kwh
            total_cost = actual_cost
            mode = "measured"
            basis = f"100% real measured ({_fmt_span(actual_sec)})"
        else:
            # Use real recorded kWh/cost for the observed span + extrapolate only the missing time
            # at our real observed average wattage!
            rem_sec = max(0.0, target_sec - actual_sec)
            real_kwh_per_sec = actual_kwh / actual_sec
            extra_kwh = real_kwh_per_sec * rem_sec
            # If we have >= 24h of real history, use the real observed effective €/kWh (captures real HP/HC mix);
            # if < 24h, use the configured daily blended tariff for the unmeasured remainder.
            if actual_sec >= 86400.0 and actual_kwh > 0:
                eff_price = actual_cost / actual_kwh
            else:
                eff_price = blended_price
            total_kwh = actual_kwh + extra_kwh
            total_cost = actual_cost + (extra_kwh * eff_price)
            mode = "extrapolated"
            basis = f"Scaled from {_fmt_span(actual_sec)} real data"

        return {
            "kwh": round(total_kwh, 3 if target_days < 2 else 2),
            "cost": round(total_cost, 2),
            "co2_kg": round((total_kwh * co2_g_kwh) / 1000.0, 2),
            "actual_kwh": round(actual_kwh, 4),
            "actual_cost": round(actual_cost, 4),
            "actual_seconds": int(actual_sec),
            "coverage_pct": coverage_pct,
            "mode": mode,
            "basis": basis,
        }

    def snapshot(self) -> dict[str, Any]:
        now_dt = datetime.datetime.now()
        live = list(self._live_series)
        avg_w = round(sum(p["watts"] for p in live) / len(live), 1) if live else self._current_watts
        peak_w = round(max((p["watts"] for p in live), default=self._current_watts), 1)

        blended_price = self._blended_daily_price_kwh()
        co2_g_kwh = float(self._config.get("co2_g_kwh", 50.0))

        # Select real calendar windows from persisted history
        cutoff_24h = (now_dt - datetime.timedelta(hours=24)).strftime("%Y-%m-%d %H")
        buckets_day = [b for k, b in sorted(self._hourly.items()) if k >= cutoff_24h]

        cutoff_7d = (now_dt - datetime.timedelta(days=6)).strftime("%Y-%m-%d")
        buckets_week = [b for k, b in sorted(self._daily.items()) if k >= cutoff_7d]

        cutoff_30d = (now_dt - datetime.timedelta(days=29)).strftime("%Y-%m-%d")
        buckets_month = [b for k, b in sorted(self._daily.items()) if k >= cutoff_30d]

        cutoff_365d = (now_dt - datetime.timedelta(days=364)).strftime("%Y-%m-%d")
        buckets_year = [b for k, b in sorted(self._daily.items()) if k >= cutoff_365d]

        # Overall recorded history stats
        all_daily = list(self._daily.values())
        total_hist_sec = sum(_bucket_seconds(b) for b in all_daily)
        total_hist_kwh = sum(float(b.get("kwh") or 0.0) for b in all_daily)
        total_hist_cost = sum(float(b.get("cost") or 0.0) for b in all_daily)
        hist_avg_w = round((total_hist_kwh / (total_hist_sec / 3600.0)) * 1000.0, 1) if total_hist_sec > 0 else avg_w

        # Hourly evolution (up to 48h)
        hourly_list = []
        for k in sorted(self._hourly.keys())[-48:]:
            b = self._hourly[k]
            aw = round(b["watts_sum"] / max(1, b["samples"]), 1)
            hourly_list.append({
                "key": k,
                "label": k.split(" ")[1] + "h",
                "avg_watts": aw,
                "max_watts": round(b["max_w"], 1),
                "kwh": round(b["kwh"], 4),
                "cost": round(b["cost"], 4),
                "seconds": int(_bucket_seconds(b)),
            })

        # Daily evolution (up to 30d)
        daily_list = []
        for k in sorted(self._daily.keys())[-30:]:
            b = self._daily[k]
            aw = round(b["watts_sum"] / max(1, b["samples"]), 1)
            daily_list.append({
                "key": k,
                "label": k[5:],
                "avg_watts": aw,
                "max_watts": round(b["max_w"], 1),
                "kwh": round(b["kwh"], 4),
                "cost": round(b["cost"], 4),
                "seconds": int(_bucket_seconds(b)),
            })

        today_key = now_dt.strftime("%Y-%m-%d")
        today_b = self._daily.get(today_key, {"kwh": 0.0, "cost": 0.0, "seconds": 0.0})

        return {
            "source": self._source,
            "current_watts": self._current_watts,
            "avg_watts": avg_w,
            "peak_watts": peak_w,
            "projected_watts": hist_avg_w,
            "active_tariff": {
                "price_kwh": self._active_price_kwh(now_dt),
                "blended_kwh": round(blended_price, 4),
                "is_offpeak": self._is_offpeak(now_dt),
                "currency": self._config["currency"],
            },
            "today_metered": {
                "kwh": round(float(today_b.get("kwh") or 0.0), 4),
                "cost": round(float(today_b.get("cost") or 0.0), 4),
                "seconds": int(_bucket_seconds(today_b)),
            },
            "history_totals": {
                "seconds": int(total_hist_sec),
                "span_label": _fmt_span(total_hist_sec),
                "days_recorded": len(self._daily),
                "kwh": round(total_hist_kwh, 4),
                "cost": round(total_hist_cost, 4),
                "avg_watts": hist_avg_w,
            },
            "projections": {
                "day": self._compute_period(buckets_day, 1.0, avg_w, blended_price, co2_g_kwh),
                "week": self._compute_period(buckets_week, 7.0, hist_avg_w, blended_price, co2_g_kwh),
                "month": self._compute_period(buckets_month, 30.4375, hist_avg_w, blended_price, co2_g_kwh),
                "year": self._compute_period(buckets_year, 365.25, hist_avg_w, blended_price, co2_g_kwh),
            },
            "config": dict(self._config),
            "series": {
                "live": live,
                "hourly": hourly_list,
                "daily": daily_list,
            },
        }
