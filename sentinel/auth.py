"""Zero-dependency PBKDF2 authentication and session manager for Sentinel."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from typing import Any


PBKDF2_ITERATIONS = 310_000
DEFAULT_SESSION_TTL = 24 * 3600        # 24 hours
REMEMBER_SESSION_TTL = 14 * 24 * 3600  # 14 days
RATE_WINDOW_SEC = 300                  # 5 minutes
RATE_MAX_FAILURES = 8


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


def _hash_password(password: str, salt: bytes | None = None) -> dict[str, Any]:
    if salt is None:
        salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return {
        "algo": "pbkdf2_sha256",
        "iterations": PBKDF2_ITERATIONS,
        "salt": base64.b64encode(salt).decode("ascii"),
        "hash": base64.b64encode(dk).decode("ascii"),
    }


def _verify_password(password: str, record: dict[str, Any]) -> bool:
    try:
        salt = base64.b64decode(record["salt"])
        expected = base64.b64decode(record["hash"])
        iters = int(record.get("iterations", PBKDF2_ITERATIONS))
        actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iters)
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


class AuthManager:
    """Manages local user accounts, session tokens, and login rate limiting."""

    def __init__(self, data_dir: str) -> None:
        self.data_dir = os.path.abspath(data_dir)
        self.users_path = os.path.join(self.data_dir, "auth.json")
        self.sessions_path = os.path.join(self.data_dir, ".sessions.json")
        self.audit_path = os.path.join(self.data_dir, "auth_audit.json")
        self._users: dict[str, dict[str, Any]] = {}
        self._sessions: dict[str, dict[str, Any]] = {}
        self._failures: dict[str, list[float]] = {}
        self._audit: list[dict[str, Any]] = []
        self.reload()

    def reload(self) -> None:
        if os.path.isfile(self.users_path):
            try:
                with open(self.users_path, "r", encoding="utf-8") as fh:
                    raw = json.load(fh)
                self._users = raw.get("users", {}) if isinstance(raw, dict) else {}
            except Exception:
                self._users = {}
        else:
            self._users = {}

        if os.path.isfile(self.sessions_path):
            try:
                with open(self.sessions_path, "r", encoding="utf-8") as fh:
                    raw = json.load(fh)
                now = time.time()
                self._sessions = {
                    tok: info
                    for tok, info in (raw.get("sessions", {}) if isinstance(raw, dict) else {}).items()
                    if isinstance(info, dict) and float(info.get("expires_at", 0)) > now
                }
            except Exception:
                self._sessions = {}

        if os.path.isfile(self.audit_path):
            try:
                with open(self.audit_path, "r", encoding="utf-8") as fh:
                    self._audit = json.load(fh).get("events", [])[-120:]
            except Exception:
                self._audit = []

    def record_audit(self, event: str, username: str, client_ip: str, ok: bool = True, detail: str = "") -> None:
        self._audit.append({
            "ts": int(time.time()),
            "event": event,
            "username": username,
            "ip": client_ip,
            "ok": ok,
            "detail": detail,
        })
        if len(self._audit) > 120:
            self._audit = self._audit[-120:]
        try:
            _atomic_write_json_private = _atomic_write_private
            _atomic_write_json_private(self.audit_path, {"events": self._audit})
        except OSError:
            pass

    def get_audit_summary(self) -> dict[str, Any]:
        now = time.time()
        active_sessions = sum(1 for s in self._sessions.values() if float(s.get("expires_at", 0)) > now)
        failed_count = sum(1 for e in self._audit if not e.get("ok"))
        return {
            "active_sessions": active_sessions,
            "failed_count": failed_count,
            "events": list(reversed(self._audit[-40:])),
        }

    def _save_users(self) -> None:
        _atomic_write_private(self.users_path, {"version": 1, "users": self._users})

    def _save_sessions(self) -> None:
        now = time.time()
        self._sessions = {
            tok: info for tok, info in self._sessions.items() if float(info.get("expires_at", 0)) > now
        }
        try:
            _atomic_write_private(self.sessions_path, {"sessions": self._sessions})
        except OSError:
            pass

    def has_users(self) -> bool:
        if not self._users and os.path.isfile(self.users_path):
            self.reload()
        return len(self._users) > 0

    def list_users(self) -> list[str]:
        return sorted(self._users.keys())

    def set_user(self, username: str, password: str) -> None:
        uname = username.strip()
        if not uname or len(uname) > 64 or any(c.isspace() for c in uname):
            raise ValueError("Username must be 1–64 non-whitespace characters.")
        if len(password) < 8:
            raise ValueError("Password must be at least 8 characters long.")
        self._users[uname] = {
            **_hash_password(password),
            "updated_at": int(time.time()),
        }
        self._save_users()

    def delete_user(self, username: str) -> bool:
        if username in self._users:
            del self._users[username]
            self._save_users()
            # Revoke sessions for removed user
            self._sessions = {k: v for k, v in self._sessions.items() if v.get("username") != username}
            self._save_sessions()
            return True
        return False

    def verify_credentials(self, username: str, password: str) -> bool:
        if os.path.isfile(self.users_path):
            # Reload if file changed on disk (e.g., via CLI tool)
            self.reload()
        record = self._users.get(username.strip())
        if not record:
            # Dummy PBKDF2 run to equalize timing
            _hash_password(password, b"\x00" * 16)
            return False
        return _verify_password(password, record)

    def create_session(self, username: str, remember: bool = False) -> tuple[str, int]:
        ttl = REMEMBER_SESSION_TTL if remember else DEFAULT_SESSION_TTL
        token = secrets.token_urlsafe(32)
        now = time.time()
        self._sessions[token] = {
            "username": username.strip(),
            "created_at": int(now),
            "expires_at": int(now + ttl),
        }
        self._save_sessions()
        return token, ttl

    def get_session(self, token: str | None) -> dict[str, Any] | None:
        if not token:
            return None
        info = self._sessions.get(token)
        if not info:
            return None
        if time.time() >= float(info.get("expires_at", 0)):
            self._sessions.pop(token, None)
            self._save_sessions()
            return None
        return info

    def revoke_session(self, token: str | None) -> None:
        if token and token in self._sessions:
            self._sessions.pop(token, None)
            self._save_sessions()

    def check_rate_limit(self, client_ip: str) -> int:
        """Return seconds to wait if rate-limited, or 0 if allowed."""
        now = time.time()
        cutoff = now - RATE_WINDOW_SEC
        attempts = [t for t in self._failures.get(client_ip, []) if t > cutoff]
        self._failures[client_ip] = attempts
        if len(attempts) >= RATE_MAX_FAILURES:
            oldest = attempts[0]
            return max(1, int(RATE_WINDOW_SEC - (now - oldest)))
        return 0

    def record_failure(self, client_ip: str) -> None:
        self._failures.setdefault(client_ip, []).append(time.time())

    def clear_failures(self, client_ip: str) -> None:
        self._failures.pop(client_ip, None)
