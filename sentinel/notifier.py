"""Zero-dependency free phone push notification engine (ntfy.sh, Telegram Bot, Discord/Webhook)."""

from __future__ import annotations

import json
import os
import secrets
import threading
import time
import urllib.error
import urllib.request
from typing import Any


def _atomic_write_private(path: str, data: dict[str, Any]) -> None:
    tmp = f"{path}.tmp.{os.getpid()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def generate_private_topic() -> str:
    return f"sentinel-{secrets.token_hex(8)}"


def send_ntfy(
    server_url: str,
    topic: str,
    title: str,
    message: str,
    severity: str = "info",
    token: str = "",
    click_url: str = "",
) -> tuple[bool, str]:
    base = (server_url or "https://ntfy.sh").strip().rstrip("/")
    clean_topic = (topic or "").strip().strip("/")
    if not base.startswith(("http://", "https://")):
        return False, "ntfy server URL must start with http:// or https://"
    if not clean_topic or any(c.isspace() for c in clean_topic):
        return False, "Invalid ntfy topic name"

    url = f"{base}/{clean_topic}"
    prio_map = {"critical": "5", "warning": "4", "resolved": "2", "info": "3"}
    tag_map = {
        "critical": "rotating_light,sentinel",
        "warning": "warning,sentinel",
        "resolved": "white_check_mark,sentinel",
        "info": "bell,sentinel",
    }
    headers = {
        "Title": f"SENTINEL: {title}".encode("ascii", "ignore").decode("ascii") or "SENTINEL Alert",
        "Priority": prio_map.get(severity, "3"),
        "Tags": tag_map.get(severity, "bell"),
        "User-Agent": "Sentinel-Notifier/1.0",
        "Content-Type": "text/plain; charset=utf-8",
    }
    if click_url and click_url.startswith(("http://", "https://")):
        headers["Click"] = click_url
    if token.strip():
        headers["Authorization"] = f"Bearer {token.strip()}"

    req = urllib.request.Request(url, data=message.encode("utf-8"), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            return 200 <= resp.status < 300, f"HTTP {resp.status}"
    except urllib.error.HTTPError as exc:
        return False, f"HTTP {exc.code} {exc.reason}"
    except Exception as exc:
        return False, str(exc)


def send_telegram(
    bot_token: str,
    chat_id: str,
    title: str,
    message: str,
    severity: str = "info",
) -> tuple[bool, str]:
    tok = (bot_token or "").strip()
    cid = (chat_id or "").strip()
    if not tok or ":" not in tok:
        return False, "Invalid Telegram bot token"
    if not cid:
        return False, "Missing Telegram chat ID"

    icon = {"critical": "🚨", "warning": "⚠️", "resolved": "✅"}.get(severity, "🔔")
    safe_title = title.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    safe_msg = message.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    text = f"{icon} <b>SENTINEL // {safe_title}</b>\n{safe_msg}"

    url = f"https://api.telegram.org/bot{tok}/sendMessage"
    body = json.dumps({
        "chat_id": cid,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json", "User-Agent": "Sentinel-Notifier/1.0"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            return 200 <= resp.status < 300, f"HTTP {resp.status}"
    except urllib.error.HTTPError as exc:
        return False, f"HTTP {exc.code} {exc.reason}"
    except Exception as exc:
        return False, str(exc)


def send_webhook(url: str, title: str, message: str, severity: str = "info") -> tuple[bool, str]:
    clean_url = (url or "").strip()
    if not clean_url.startswith(("http://", "https://")):
        return False, "Invalid webhook URL"

    color = 0xFF2E97 if severity == "critical" else (0xFBBF24 if severity == "warning" else 0x00D4FF)
    payload = {
        "content": f"**[SENTINEL {severity.upper()}]** {title} — {message}",
        "text": f"[SENTINEL {severity.upper()}] {title} — {message}",
        "embeds": [{"title": f"SENTINEL // {title}", "description": message, "color": color}],
        "sentinel": {"severity": severity, "title": title, "message": message, "ts": int(time.time())},
    }
    req = urllib.request.Request(
        clean_url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": "Sentinel-Notifier/1.0"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            return 200 <= resp.status < 300, f"HTTP {resp.status}"
    except urllib.error.HTTPError as exc:
        return False, f"HTTP {exc.code} {exc.reason}"
    except Exception as exc:
        return False, str(exc)


class Notifier:
    """Manages free phone push channels (ntfy, Telegram, Webhook) with non-blocking delivery."""

    def __init__(self, data_dir: str, default_click_url: str | None = None) -> None:
        self.data_dir = os.path.abspath(data_dir)
        self.config_path = os.path.join(self.data_dir, "notifications_config.json")
        self._lock = threading.Lock()
        self._deliveries: list[dict[str, Any]] = []
        click_url = default_click_url if default_click_url is not None else os.environ.get("SENTINEL_PUBLIC_URL", "")
        self._config: dict[str, Any] = {
            "ntfy": {
                "enabled": False,
                "server_url": "https://ntfy.sh",
                "topic": generate_private_topic(),
                "token": "",
                "click_url": click_url,
            },
            "telegram": {
                "enabled": False,
                "bot_token": "",
                "chat_id": "",
            },
            "webhook": {
                "enabled": False,
                "url": "",
            },
            "events": {
                "critical": True,
                "warning": True,
                "resolved": True,
                "security": True,
            },
        }
        self._load()

    def _load(self) -> None:
        if os.path.isfile(self.config_path):
            try:
                with open(self.config_path, "r", encoding="utf-8") as fh:
                    saved = json.load(fh)
                if isinstance(saved, dict):
                    for sec in ("ntfy", "telegram", "webhook", "events"):
                        if isinstance(saved.get(sec), dict):
                            self._config[sec].update(saved[sec])
                    if not self._config["ntfy"].get("topic"):
                        self._config["ntfy"]["topic"] = generate_private_topic()
            except Exception:
                pass
        else:
            self._save()

    def _save(self) -> None:
        try:
            _atomic_write_private(self.config_path, self._config)
        except OSError:
            pass

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "config": json.loads(json.dumps(self._config)),
                "deliveries": list(reversed(self._deliveries[-30:])),
            }

    def update_config(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            if isinstance(payload.get("ntfy"), dict):
                n = payload["ntfy"]
                if "enabled" in n:
                    self._config["ntfy"]["enabled"] = bool(n["enabled"])
                if "server_url" in n:
                    self._config["ntfy"]["server_url"] = str(n["server_url"] or "https://ntfy.sh").strip()
                if "topic" in n:
                    topic = str(n["topic"] or "").strip()
                    self._config["ntfy"]["topic"] = topic or generate_private_topic()
                if "token" in n:
                    self._config["ntfy"]["token"] = str(n["token"] or "").strip()
                if "click_url" in n:
                    self._config["ntfy"]["click_url"] = str(n["click_url"] or "").strip()

            if isinstance(payload.get("telegram"), dict):
                t = payload["telegram"]
                if "enabled" in t:
                    self._config["telegram"]["enabled"] = bool(t["enabled"])
                if "bot_token" in t:
                    self._config["telegram"]["bot_token"] = str(t["bot_token"] or "").strip()
                if "chat_id" in t:
                    self._config["telegram"]["chat_id"] = str(t["chat_id"] or "").strip()

            if isinstance(payload.get("webhook"), dict):
                w = payload["webhook"]
                if "enabled" in w:
                    self._config["webhook"]["enabled"] = bool(w["enabled"])
                if "url" in w:
                    self._config["webhook"]["url"] = str(w["url"] or "").strip()

            if isinstance(payload.get("events"), dict):
                ev = payload["events"]
                for key in ("critical", "warning", "resolved", "security"):
                    if key in ev:
                        self._config["events"][key] = bool(ev[key])

            self._save()
        return self.snapshot()

    def regenerate_ntfy_topic(self) -> dict[str, Any]:
        with self._lock:
            self._config["ntfy"]["topic"] = generate_private_topic()
            self._save()
        return self.snapshot()

    def _record(self, channel: str, title: str, severity: str, ok: bool, detail: str) -> None:
        with self._lock:
            self._deliveries.append({
                "ts": int(time.time()),
                "channel": channel,
                "title": title,
                "severity": severity,
                "ok": ok,
                "detail": detail[:140],
            })
            if len(self._deliveries) > 50:
                self._deliveries = self._deliveries[-50:]

    def _should_send(self, event_kind: str) -> bool:
        with self._lock:
            ev = self._config["events"]
            if event_kind == "critical":
                return bool(ev.get("critical", True))
            if event_kind == "warning":
                return bool(ev.get("warning", True))
            if event_kind == "resolved":
                return bool(ev.get("resolved", True))
            if event_kind == "security":
                return bool(ev.get("security", True))
            return True

    def notify(self, title: str, message: str, severity: str = "info", event_kind: str = "critical") -> None:
        """Fire-and-forget dispatch to all enabled phone notification channels."""
        if not self._should_send(event_kind):
            return
        with self._lock:
            cfg = json.loads(json.dumps(self._config))

        def _dispatch() -> None:
            if cfg["ntfy"].get("enabled") and cfg["ntfy"].get("topic"):
                ok, detail = send_ntfy(
                    cfg["ntfy"].get("server_url", "https://ntfy.sh"),
                    cfg["ntfy"].get("topic", ""),
                    title, message, severity=severity,
                    token=cfg["ntfy"].get("token", ""),
                    click_url=cfg["ntfy"].get("click_url", ""),
                )
                self._record("ntfy", title, severity, ok, detail)

            if cfg["telegram"].get("enabled") and cfg["telegram"].get("bot_token") and cfg["telegram"].get("chat_id"):
                ok, detail = send_telegram(
                    cfg["telegram"]["bot_token"],
                    cfg["telegram"]["chat_id"],
                    title, message, severity=severity,
                )
                self._record("telegram", title, severity, ok, detail)

            if cfg["webhook"].get("enabled") and cfg["webhook"].get("url"):
                ok, detail = send_webhook(cfg["webhook"]["url"], title, message, severity=severity)
                self._record("webhook", title, severity, ok, detail)

        threading.Thread(target=_dispatch, daemon=True, name="sentinel-notify").start()

    def send_test(self, channel: str = "ntfy", override_config: dict[str, Any] | None = None) -> dict[str, Any]:
        with self._lock:
            cfg = json.loads(json.dumps(self._config))
        if isinstance(override_config, dict):
            for sec in ("ntfy", "telegram", "webhook"):
                if isinstance(override_config.get(sec), dict):
                    cfg[sec].update(override_config[sec])

        title = "Phone Push Connected"
        message = "SENTINEL notifications are active on your phone! You will receive live alerts for CPU/RAM/Disk, service outages, Docker crashes & security events."

        if channel == "ntfy":
            ok, detail = send_ntfy(
                cfg["ntfy"].get("server_url", "https://ntfy.sh"),
                cfg["ntfy"].get("topic", ""),
                title, message, severity="info",
                token=cfg["ntfy"].get("token", ""),
                click_url=cfg["ntfy"].get("click_url", ""),
            )
            self._record("ntfy", "Test Push", "info", ok, detail)
            return {"ok": ok, "channel": "ntfy", "detail": detail, "notifications": self.snapshot()}

        if channel == "telegram":
            ok, detail = send_telegram(
                cfg["telegram"].get("bot_token", ""),
                cfg["telegram"].get("chat_id", ""),
                title, message, severity="info",
            )
            self._record("telegram", "Test Push", "info", ok, detail)
            return {"ok": ok, "channel": "telegram", "detail": detail, "notifications": self.snapshot()}

        if channel == "webhook":
            ok, detail = send_webhook(cfg["webhook"].get("url", ""), title, message, severity="info")
            self._record("webhook", "Test Push", "info", ok, detail)
            return {"ok": ok, "channel": "webhook", "detail": detail, "notifications": self.snapshot()}

        return {"ok": False, "detail": f"Unknown channel: {channel}"}
