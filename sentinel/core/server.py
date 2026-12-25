"""Zero-dependency asyncio HTTP/1.1 + RFC 6455 WebSocket server for Sentinel."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import mimetypes
import os
import re
import struct
import time
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlencode, urlparse

from ..modules.alerts import METRIC_EVAL_INTERVAL_SEC, AlertsManager
from ..modules.backups import BackupsManager
from ..modules.connections import ConnectionHistoryManager
from ..modules.docker import DockerManager
from ..modules.hardware import HardwareInventory
from ..modules.logs import LogsManager
from ..modules.monitor import SystemMonitor
from ..modules.network import NetworkMapper
from ..modules.notifier import Notifier
from ..modules.power import PowerManager
from ..modules.security import SecurityMonitor
from ..modules.updates import UpdatesManager
from ..modules.uptime import UptimeManager
from ..paths import DataLayout, default_data_dir, migrate_legacy_files
from .auth import AuthManager
from .proxy import PROXY_SHIM_JS, ServiceProxy
from .terminal import PtySession, run_one_shot_command


WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
SESSION_COOKIE = "sentinel_session"

MIME_OVERRIDES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
}


def _parse_cookies(cookie_header: str) -> dict[str, str]:
    cookies: dict[str, str] = {}
    for part in cookie_header.split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            cookies[k.strip()] = v.strip()
    return cookies


def _ws_encode_frame(payload: bytes, opcode: int = 0x1) -> bytes:
    header = bytearray([0x80 | (opcode & 0x0F)])
    length = len(payload)
    if length < 126:
        header.append(length)
    elif length < 65536:
        header.append(126)
        header.extend(struct.pack("!H", length))
    else:
        header.append(127)
        header.extend(struct.pack("!Q", length))
    return bytes(header) + payload


async def _ws_read_frame(reader: asyncio.StreamReader) -> tuple[int, bytes] | None:
    try:
        hdr = await reader.readexactly(2)
    except (asyncio.IncompleteReadError, ConnectionError):
        return None
    b1, b2 = hdr[0], hdr[1]
    opcode = b1 & 0x0F
    masked = bool(b2 & 0x80)
    length = b2 & 0x7F
    if length == 126:
        length = struct.unpack("!H", await reader.readexactly(2))[0]
    elif length == 127:
        length = struct.unpack("!Q", await reader.readexactly(8))[0]
    mask_key = await reader.readexactly(4) if masked else b""
    payload = await reader.readexactly(length) if length > 0 else b""
    if masked and payload:
        payload = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))
    return opcode, payload


class SentinelServer:
    """Async HTTP + WebSocket server for monitoring, terminal, Docker, logs, uptime, alerts & security."""

    def __init__(
        self,
        static_dir: str,
        host: str = "0.0.0.0",
        port: int = 8080,
        data_dir: str | None = None,
    ) -> None:
        self.static_dir = os.path.abspath(static_dir)
        self.root_dir = os.path.dirname(self.static_dir)
        self.data_dir = os.path.abspath(data_dir or default_data_dir(self.root_dir))
        self.data_layout = DataLayout(self.data_dir)
        migrate_legacy_files(self.root_dir, self.data_dir)
        self.host = host
        self.port = port
        self.auth = AuthManager(self.data_dir)
        self.monitor = SystemMonitor(history_size=60)
        self.docker = DockerManager(data_dir=self.data_dir)
        self.service_proxy = ServiceProxy(self.docker, session_cookie=SESSION_COOKIE)
        self.logs = LogsManager(self.docker)
        self.uptime = UptimeManager(self.data_dir, self_port=port if port > 0 else 8095)
        self.notifier = Notifier(self.data_dir)
        self.alerts = AlertsManager(self.data_dir, notifier=self.notifier)
        self.security = SecurityMonitor(self.auth, docker=self.docker)
        self.updates = UpdatesManager(self.docker)
        self.hardware = HardwareInventory()
        self.network_map = NetworkMapper(self.docker)
        self.connections = ConnectionHistoryManager(self.auth)
        self.backups = BackupsManager(self.data_dir)
        self.power = PowerManager(self.data_dir)
        self._server: asyncio.AbstractServer | None = None
        self._bg_tasks: list[asyncio.Task[None]] = []
        self._latest_metrics: dict[str, Any] = self.monitor.sample()
        self.power.record_sample(self._latest_metrics)

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle_client, self.host, self.port)
        self._bg_tasks = [
            asyncio.create_task(self._sample_loop()),
            asyncio.create_task(self._uptime_and_docker_alert_loop()),
        ]

    async def stop(self) -> None:
        for task in self._bg_tasks:
            task.cancel()
        for task in self._bg_tasks:
            try:
                await task
            except asyncio.CancelledError:
                pass
        self._bg_tasks.clear()
        self.power._save_history()
        if self._server:
            self._server.close()
            await self._server.wait_closed()

    async def _sample_loop(self) -> None:
        loop = asyncio.get_running_loop()
        last_alert_eval = 0.0
        while True:
            try:
                self._latest_metrics = await loop.run_in_executor(None, self.monitor.sample)
                self.power.record_sample(self._latest_metrics)
                now_mono = time.monotonic()
                if now_mono - last_alert_eval >= METRIC_EVAL_INTERVAL_SEC:
                    last_alert_eval = now_mono
                    await loop.run_in_executor(None, self.alerts.evaluate, self._latest_metrics, None, None)
            except Exception:
                pass
            await asyncio.sleep(1.5)

    async def _uptime_and_docker_alert_loop(self) -> None:
        loop = asyncio.get_running_loop()
        await asyncio.sleep(1.0)
        tick = 0
        while True:
            try:
                await loop.run_in_executor(None, self.docker.refresh_stats_cache, None)
                await loop.run_in_executor(None, self.uptime.check_due)
                up_snap = self.uptime.snapshot()
                dk_snap = None
                bk_snap = None
                if tick % 2 == 0:
                    dk_snap = await loop.run_in_executor(None, self.docker.list_containers, False)
                if tick % 30 == 1:
                    bk_snap = await loop.run_in_executor(None, self.backups.snapshot, False)
                await loop.run_in_executor(None, self.alerts.evaluate, None, up_snap, dk_snap, bk_snap)
            except Exception:
                pass
            tick += 1
            await asyncio.sleep(6.0)

    def _client_ip(self, headers: dict[str, str], writer: asyncio.StreamWriter) -> str:
        cf_ip = headers.get("cf-connecting-ip", "").strip()
        if cf_ip:
            return cf_ip
        xff = headers.get("x-forwarded-for", "").split(",")[0].strip()
        if xff:
            return xff
        peer = writer.get_extra_info("peername")
        return peer[0] if isinstance(peer, tuple) and peer else "unknown"

    def _is_https(self, headers: dict[str, str]) -> bool:
        return headers.get("x-forwarded-proto", "").lower() == "https"

    def _session_cookie_header(self, token: str, max_age: int, is_https: bool) -> str:
        parts = [
            f"{SESSION_COOKIE}={token}",
            "Path=/",
            f"Max-Age={max_age}",
            "HttpOnly",
            "SameSite=Lax",
        ]
        if is_https:
            parts.append("Secure")
        return "; ".join(parts)

    async def _send_http(
        self,
        writer: asyncio.StreamWriter,
        status: int,
        reason: str,
        body: bytes,
        content_type: str = "application/json; charset=utf-8",
        extra_headers: list[tuple[str, str]] | None = None,
    ) -> None:
        headers = [
            f"HTTP/1.1 {status} {reason}",
            f"Content-Type: {content_type}",
            f"Content-Length: {len(body)}",
            "Cache-Control: no-store",
            "X-Content-Type-Options: nosniff",
            "Connection: close",
        ]
        if extra_headers:
            for k, v in extra_headers:
                headers.append(f"{k}: {v}")
        raw = ("\r\n".join(headers) + "\r\n\r\n").encode("utf-8") + body
        writer.write(raw)
        await writer.drain()

    async def _send_json(
        self,
        writer: asyncio.StreamWriter,
        data: Any,
        status: int = 200,
        reason: str = "OK",
        extra_headers: list[tuple[str, str]] | None = None,
    ) -> None:
        body = json.dumps(data, separators=(",", ":")).encode("utf-8")
        await self._send_http(writer, status, reason, body, "application/json; charset=utf-8", extra_headers)

    async def _send_redirect(
        self,
        writer: asyncio.StreamWriter,
        location: str,
        extra_headers: list[tuple[str, str]] | None = None,
    ) -> None:
        hdrs = [("Location", location)]
        if extra_headers:
            hdrs.extend(extra_headers)
        await self._send_http(writer, 302, "Found", b"", "text/plain; charset=utf-8", hdrs)

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            request_line_raw = await asyncio.wait_for(reader.readline(), timeout=10.0)
            if not request_line_raw:
                return
            request_line = request_line_raw.decode("utf-8", errors="replace").strip()
            parts = request_line.split()
            if len(parts) < 2:
                return
            method, target = parts[0].upper(), parts[1]

            headers: dict[str, str] = {}
            while True:
                line = await asyncio.wait_for(reader.readline(), timeout=10.0)
                if not line or line in (b"\r\n", b"\n"):
                    break
                decoded = line.decode("utf-8", errors="replace").strip()
                if ":" in decoded:
                    k, v = decoded.split(":", 1)
                    headers[k.strip().lower()] = v.strip()

            parsed = urlparse(target)
            path = unquote(parsed.path)
            raw_query = parsed.query
            query = parse_qs(raw_query)
            cookies = _parse_cookies(headers.get("cookie", ""))
            session_token = cookies.get(SESSION_COOKIE)
            session = self.auth.get_session(session_token)

            if headers.get("upgrade", "").lower() == "websocket":
                if path == "/ws/terminal":
                    if session is None:
                        await self._send_json(writer, {"error": "Unauthorized"}, 401, "Unauthorized")
                        return
                    await self._handle_ws_terminal(reader, writer, headers, query)
                    return
                m_svc_ws = re.match(r"^/svc/([^/]+)(/.*)?$", path)
                if m_svc_ws and m_svc_ws.group(1) != "__shim.js":
                    if session is None:
                        await self._send_json(writer, {"error": "Unauthorized"}, 401, "Unauthorized")
                        return
                    await self.service_proxy.handle_ws(
                        m_svc_ws.group(1),
                        m_svc_ws.group(2) or "/",
                        raw_query,
                        headers,
                        reader,
                        writer,
                    )
                    return

            is_svc_path = path.startswith("/svc/")
            max_body = 50 * 1024 * 1024 if is_svc_path else 2 * 1024 * 1024
            body = b""
            if "chunked" in headers.get("transfer-encoding", "").lower():
                chunks: list[bytes] = []
                total_len = 0
                while True:
                    sz_line = await asyncio.wait_for(reader.readline(), timeout=15.0)
                    if not sz_line:
                        break
                    sz_str = sz_line.decode("latin-1", errors="replace").split(";", 1)[0].strip()
                    if not sz_str:
                        continue
                    c_sz = int(sz_str, 16)
                    if c_sz == 0:
                        await asyncio.wait_for(reader.readline(), timeout=10.0)
                        break
                    total_len += c_sz
                    if total_len > max_body:
                        await self._send_json(writer, {"error": "Payload too large"}, 413, "Payload Too Large")
                        return
                    chunks.append(await asyncio.wait_for(reader.readexactly(c_sz), timeout=60.0))
                    await asyncio.wait_for(reader.readline(), timeout=10.0)
                body = b"".join(chunks)
            else:
                content_length = int(headers.get("content-length", "0") or "0")
                if content_length > 0:
                    if content_length > max_body:
                        await self._send_json(writer, {"error": "Payload too large"}, 413, "Payload Too Large")
                        return
                    body = await asyncio.wait_for(reader.readexactly(content_length), timeout=60.0 if is_svc_path else 15.0)

            await self._route_http(method, path, query, headers, body, session, session_token, writer, raw_query=raw_query)
        except (asyncio.TimeoutError, asyncio.IncompleteReadError, ConnectionError):
            pass
        except Exception as exc:
            try:
                await self._send_json(writer, {"error": str(exc)}, 500, "Internal Server Error")
            except Exception:
                pass
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass

    def _parse_json_body(self, body: bytes) -> dict[str, Any] | None:
        try:
            data = json.loads(body.decode("utf-8") or "{}")
            return data if isinstance(data, dict) else {}
        except json.JSONDecodeError:
            return None

    async def _route_http(
        self,
        method: str,
        path: str,
        query: dict[str, list[str]],
        headers: dict[str, str],
        body: bytes,
        session: dict[str, Any] | None,
        session_token: str | None,
        writer: asyncio.StreamWriter,
        raw_query: str | None = None,
    ) -> None:
        if raw_query is None:
            raw_query = urlencode(query, doseq=True) if query else ""
        loop = asyncio.get_running_loop()

        # Public health endpoint
        if method == "GET" and path == "/api/health":
            await self._send_json(writer, {"status": "ok", "service": "sentinel"})
            return

        # Auth status
        if method == "GET" and path == "/api/auth/status":
            await self._send_json(
                writer,
                {
                    "authenticated": session is not None,
                    "username": session["username"] if session else None,
                    "setup_required": not self.auth.has_users(),
                },
            )
            return

        # First-time setup
        if method == "POST" and path == "/api/auth/setup":
            if self.auth.has_users():
                await self._send_json(writer, {"ok": False, "error": "Setup already completed."}, 403, "Forbidden")
                return
            payload = self._parse_json_body(body)
            if payload is None:
                await self._send_json(writer, {"ok": False, "error": "Invalid JSON"}, 400, "Bad Request")
                return
            username = str(payload.get("username", "")).strip()
            password = str(payload.get("password", ""))
            remember = bool(payload.get("remember", True))
            client_ip = self._client_ip(headers, writer)
            try:
                self.auth.set_user(username, password)
            except ValueError as exc:
                await self._send_json(writer, {"ok": False, "error": str(exc)}, 400, "Bad Request")
                return
            tok, ttl = self.auth.create_session(username, remember=remember)
            self.auth.record_audit("setup", username, client_ip, ok=True, detail="Initial admin created")
            cookie = self._session_cookie_header(tok, ttl, self._is_https(headers))
            await self._send_json(writer, {"ok": True, "username": username}, extra_headers=[("Set-Cookie", cookie)])
            return

        # Login
        if method == "POST" and path == "/api/auth/login":
            client_ip = self._client_ip(headers, writer)
            wait_sec = self.auth.check_rate_limit(client_ip)
            if wait_sec > 0:
                self.auth.record_audit("rate_limited", "-", client_ip, ok=False, detail=f"Cooldown {wait_sec}s")
                self.notifier.notify(
                    "Brute-Force Lockout",
                    f"IP {client_ip} was rate-limited on Sentinel login ({wait_sec}s cooldown)",
                    severity="critical",
                    event_kind="security",
                )
                await self._send_json(
                    writer,
                    {"ok": False, "error": f"Too many failed attempts. Try again in {wait_sec}s."},
                    429,
                    "Too Many Requests",
                )
                return
            payload = self._parse_json_body(body)
            if payload is None:
                await self._send_json(writer, {"ok": False, "error": "Invalid JSON"}, 400, "Bad Request")
                return
            username = str(payload.get("username", "")).strip()
            password = str(payload.get("password", ""))
            remember = bool(payload.get("remember", False))

            ok = await loop.run_in_executor(None, self.auth.verify_credentials, username, password)
            if not ok:
                self.auth.record_failure(client_ip)
                self.auth.record_audit("login_failed", username or "?", client_ip, ok=False, detail="Invalid credentials")
                self.notifier.notify(
                    "Failed Sentinel Login",
                    f"Invalid login attempt for user '{username or '?'}' from {client_ip}",
                    severity="warning",
                    event_kind="security",
                )
                await self._send_json(writer, {"ok": False, "error": "Invalid username or password."}, 401, "Unauthorized")
                return

            self.auth.clear_failures(client_ip)
            tok, ttl = self.auth.create_session(username, remember=remember)
            self.auth.record_audit("login", username, client_ip, ok=True, detail="Session created")
            cookie = self._session_cookie_header(tok, ttl, self._is_https(headers))
            await self._send_json(writer, {"ok": True, "username": username}, extra_headers=[("Set-Cookie", cookie)])
            return

        # Logout
        if method == "POST" and path == "/api/auth/logout":
            if session:
                self.auth.record_audit("logout", session["username"], self._client_ip(headers, writer), ok=True)
            self.auth.revoke_session(session_token)
            clear_cookie = self._session_cookie_header("", 0, self._is_https(headers))
            await self._send_json(writer, {"ok": True}, extra_headers=[("Set-Cookie", clear_cookie)])
            return

        # Login page & shared CSS (public)
        if method in ("GET", "HEAD") and path == "/login":
            if session is not None:
                await self._send_redirect(writer, "/")
                return
            await self._serve_file("login.html", writer, head_only=(method == "HEAD"))
            return

        if method in ("GET", "HEAD") and path == "/css/style.css":
            await self._serve_file("css/style.css", writer, head_only=(method == "HEAD"))
            return

        # Require authentication for everything below
        if session is None:
            if path.startswith("/api/"):
                await self._send_json(writer, {"error": "Unauthorized"}, 401, "Unauthorized")
            else:
                next_dest = quote(path if path.startswith("/") else "/", safe="/")
                await self._send_redirect(writer, f"/login?next={next_dest}")
            return

        # ---------------- Authenticated Service Reverse Proxy (/svc/<container>/...) ----------------
        if method in ("GET", "HEAD") and path == "/svc/__shim.js":
            shim_bytes = b"" if method == "HEAD" else PROXY_SHIM_JS.encode("utf-8")
            await self._send_http(writer, 200, "OK", shim_bytes, "application/javascript; charset=utf-8")
            return

        m_svc = re.match(r"^/svc/([^/]+)(/.*)?$", path)
        if m_svc:
            await self.service_proxy.handle_http(
                method=method,
                container_name=m_svc.group(1),
                subpath=m_svc.group(2) or "",
                raw_query=raw_query,
                headers=headers,
                body=body,
                is_https=self._is_https(headers),
                client_ip=self._client_ip(headers, writer),
                writer=writer,
            )
            return

        # ---------------- System Monitor ----------------
        if method == "GET" and path == "/api/system":
            await self._send_json(writer, self._latest_metrics)
            return

        # ---------------- Terminal ----------------
        if method == "POST" and path == "/api/terminal/exec":
            payload = self._parse_json_body(body)
            if payload is None:
                await self._send_json(writer, {"ok": False, "error": "Invalid JSON"}, 400, "Bad Request")
                return
            cmd = str(payload.get("command", "")).strip()
            cwd = payload.get("cwd")
            if not cmd:
                await self._send_json(writer, {"ok": False, "error": "Empty command"}, 400, "Bad Request")
                return
            res = await run_one_shot_command(cmd, cwd=cwd)
            await self._send_json(writer, res)
            return

        # ---------------- Docker Fleet ----------------
        if method == "GET" and path == "/api/docker/containers":
            include_stats = query.get("stats", ["1"])[0] != "0"
            data = await loop.run_in_executor(None, self.docker.list_containers, include_stats)
            await self._send_json(writer, data)
            return

        if method == "POST" and path == "/api/docker/service-urls":
            payload = self._parse_json_body(body)
            if payload is None:
                await self._send_json(writer, {"ok": False, "error": "Invalid JSON"}, 400, "Bad Request")
                return
            res = await loop.run_in_executor(None, self.docker.update_service_url_config, payload)
            if res.get("ok"):
                res["docker"] = await loop.run_in_executor(None, self.docker.list_containers, True)
            await self._send_json(writer, res, 200 if res.get("ok") else 400)
            return

        m_logs = re.match(r"^/api/docker/containers/([^/]+)/logs$", path)
        if method == "GET" and m_logs:
            cid = m_logs.group(1)
            try:
                tail = int(query.get("tail", ["200"])[0])
            except ValueError:
                tail = 200
            data = await loop.run_in_executor(None, self.docker.container_logs, cid, tail)
            await self._send_json(writer, data, 200 if data.get("ok") else 400)
            return

        m_insp = re.match(r"^/api/docker/containers/([^/]+)/inspect$", path)
        if method == "GET" and m_insp:
            cid = m_insp.group(1)
            data = await loop.run_in_executor(None, self.docker.container_inspect, cid)
            await self._send_json(writer, data, 200 if data.get("ok") else 400)
            return

        m_act = re.match(r"^/api/docker/containers/([^/]+)/(start|stop|restart|pause|unpause|remove)$", path)
        if method == "POST" and m_act:
            cid, action = m_act.group(1), m_act.group(2)
            payload = self._parse_json_body(body) or {}
            force = bool(payload.get("force", False))
            data = await loop.run_in_executor(None, self.docker.container_action, cid, action, force)
            if data.get("ok"):
                data["docker"] = await loop.run_in_executor(None, self.docker.list_containers, True)
                await loop.run_in_executor(None, self.alerts.evaluate, None, None, data["docker"])
            await self._send_json(writer, data, 200 if data.get("ok") else 400)
            return

        # ---------------- Logs Visualizer ----------------
        if method == "GET" and path == "/api/logs/sources":
            data = await loop.run_in_executor(None, self.logs.list_sources)
            await self._send_json(writer, data)
            return

        if method == "GET" and path == "/api/logs/query":
            stype = query.get("type", ["journal"])[0]
            sid = query.get("id", ["_all"])[0]
            level = query.get("level", ["all"])[0]
            q = query.get("q", [""])[0]
            try:
                lines = int(query.get("lines", ["250"])[0])
            except ValueError:
                lines = 250
            data = await loop.run_in_executor(None, self.logs.fetch_logs, stype, sid, lines, level, q)
            await self._send_json(writer, data)
            return

        # ---------------- Service Uptime ----------------
        if method == "GET" and path == "/api/uptime":
            await self._send_json(writer, self.uptime.snapshot())
            return

        if method == "POST" and path == "/api/uptime/monitors":
            payload = self._parse_json_body(body)
            if payload is None:
                await self._send_json(writer, {"ok": False, "error": "Invalid JSON"}, 400, "Bad Request")
                return
            try:
                mon = self.uptime.add_monitor(payload)
            except ValueError as exc:
                await self._send_json(writer, {"ok": False, "error": str(exc)}, 400, "Bad Request")
                return
            if mon.get("enabled", True):
                await loop.run_in_executor(None, self.uptime.check_one, mon["id"])
                await loop.run_in_executor(None, self.alerts.evaluate, None, self.uptime.snapshot(), None)
            await self._send_json(writer, {"ok": True, "monitor": mon, "uptime": self.uptime.snapshot()})
            return

        m_up_chk = re.match(r"^/api/uptime/monitors/([^/]+)/check$", path)
        if method == "POST" and m_up_chk:
            mid = m_up_chk.group(1)
            probe = await loop.run_in_executor(None, self.uptime.check_one, mid)
            if probe is None:
                await self._send_json(writer, {"ok": False, "error": "Monitor not found"}, 404, "Not Found")
                return
            await loop.run_in_executor(None, self.alerts.evaluate, None, self.uptime.snapshot(), None)
            await self._send_json(writer, {"ok": True, "probe": probe, "uptime": self.uptime.snapshot()})
            return

        m_up_item = re.match(r"^/api/uptime/monitors/([^/]+)$", path)
        if m_up_item:
            mid = m_up_item.group(1)
            if method == "PUT":
                payload = self._parse_json_body(body)
                if payload is None:
                    await self._send_json(writer, {"ok": False, "error": "Invalid JSON"}, 400, "Bad Request")
                    return
                try:
                    mon = self.uptime.update_monitor(mid, payload)
                except KeyError:
                    await self._send_json(writer, {"ok": False, "error": "Monitor not found"}, 404, "Not Found")
                    return
                except ValueError as exc:
                    await self._send_json(writer, {"ok": False, "error": str(exc)}, 400, "Bad Request")
                    return
                await self._send_json(writer, {"ok": True, "monitor": mon, "uptime": self.uptime.snapshot()})
                return
            if method == "DELETE":
                if not self.uptime.delete_monitor(mid):
                    await self._send_json(writer, {"ok": False, "error": "Monitor not found"}, 404, "Not Found")
                    return
                await loop.run_in_executor(None, self.alerts.evaluate, None, self.uptime.snapshot(), None)
                await self._send_json(writer, {"ok": True, "uptime": self.uptime.snapshot()})
                return

        # ---------------- Alert System ----------------
        if method == "GET" and path == "/api/alerts":
            await self._send_json(writer, self.alerts.snapshot())
            return

        if method == "POST" and path == "/api/alerts/config":
            payload = self._parse_json_body(body)
            if payload is None:
                await self._send_json(writer, {"ok": False, "error": "Invalid JSON"}, 400, "Bad Request")
                return
            snap = self.alerts.update_config(payload)
            await self._send_json(writer, {"ok": True, "alerts": snap})
            return

        if method == "POST" and path == "/api/alerts/ack":
            payload = self._parse_json_body(body) or {}
            key = str(payload.get("key", ""))
            ok = self.alerts.acknowledge(key)
            await self._send_json(writer, {"ok": ok, "alerts": self.alerts.snapshot()})
            return

        if method == "POST" and path == "/api/alerts/clear-history":
            self.alerts.clear_history()
            await self._send_json(writer, {"ok": True, "alerts": self.alerts.snapshot()})
            return

        if method == "POST" and path == "/api/alerts/test-webhook":
            payload = self._parse_json_body(body) or {}
            url = payload.get("webhook_url")
            res = await loop.run_in_executor(None, self.alerts.test_webhook, url)
            await self._send_json(writer, res, 200 if res.get("ok") else 400)
            return

        # ---------------- Phone Push Notifications ----------------
        if method == "GET" and path == "/api/notifications":
            await self._send_json(writer, self.notifier.snapshot())
            return

        if method == "POST" and path == "/api/notifications/config":
            payload = self._parse_json_body(body)
            if payload is None:
                await self._send_json(writer, {"ok": False, "error": "Invalid JSON"}, 400, "Bad Request")
                return
            snap = self.notifier.update_config(payload)
            await self._send_json(writer, {"ok": True, "notifications": snap})
            return

        if method == "POST" and path == "/api/notifications/generate-topic":
            snap = self.notifier.regenerate_ntfy_topic()
            await self._send_json(writer, {"ok": True, "notifications": snap})
            return

        if method == "POST" and path == "/api/notifications/test":
            payload = self._parse_json_body(body) or {}
            channel = str(payload.get("channel", "ntfy")).strip().lower()
            override = payload.get("config")
            res = await loop.run_in_executor(None, self.notifier.send_test, channel, override)
            await self._send_json(writer, res, 200 if res.get("ok") else 400)
            return

        # ---------------- Security Monitoring ----------------
        if method == "GET" and path == "/api/security":
            data = await loop.run_in_executor(None, self.security.snapshot)
            await self._send_json(writer, data)
            return

        # ---------------- Updates & Installed Versions ----------------
        if method == "GET" and path == "/api/updates":
            force = query.get("force", ["0"])[0] == "1"
            q = query.get("q", [""])[0]
            data = await loop.run_in_executor(None, self.updates.snapshot, force, q)
            await self._send_json(writer, data)
            return

        if method == "POST" and path == "/api/updates/upgrade":
            payload = self._parse_json_body(body)
            if payload is None:
                await self._send_json(writer, {"ok": False, "error": "Invalid JSON"}, 400, "Bad Request")
                return
            pkg = payload.get("package")
            upgrade_all = bool(payload.get("all", False))
            apt_update = bool(payload.get("apt_update", False))
            res = await loop.run_in_executor(None, self.updates.upgrade_packages, pkg, upgrade_all, apt_update)
            await self._send_json(writer, res, 200 if res.get("ok") else (403 if res.get("needs_sudoers") else 400))
            return

        # ---------------- Material / Hardware Inventory ----------------
        if method == "GET" and path == "/api/hardware":
            data = await loop.run_in_executor(None, self.hardware.snapshot)
            await self._send_json(writer, data)
            return

        # ---------------- Network Mapping (Host + Containers) ----------------
        if method == "GET" and path == "/api/network":
            data = await loop.run_in_executor(None, self.network_map.snapshot)
            await self._send_json(writer, data)
            return

        # ---------------- Connection History ----------------
        if method == "GET" and path == "/api/connections":
            data = await loop.run_in_executor(None, self.connections.snapshot)
            await self._send_json(writer, data)
            return

        # ---------------- Backup Monitoring ----------------
        if method == "GET" and path == "/api/backups":
            force = query.get("force", ["0"])[0] == "1"
            data = await loop.run_in_executor(None, self.backups.snapshot, force)
            await loop.run_in_executor(None, self.alerts.evaluate, None, None, None, data)
            await self._send_json(writer, data)
            return

        if method == "POST" and path == "/api/backups/jobs":
            payload = self._parse_json_body(body)
            if payload is None:
                await self._send_json(writer, {"ok": False, "error": "Invalid JSON"}, 400, "Bad Request")
                return
            try:
                job = self.backups.add_job(payload)
            except ValueError as exc:
                await self._send_json(writer, {"ok": False, "error": str(exc)}, 400, "Bad Request")
                return
            snap = await loop.run_in_executor(None, self.backups.snapshot, True)
            await loop.run_in_executor(None, self.alerts.evaluate, None, None, None, snap)
            await self._send_json(writer, {"ok": True, "job": job, "backups": snap})
            return

        m_bk = re.match(r"^/api/backups/jobs/([^/]+)$", path)
        if method == "DELETE" and m_bk:
            if not self.backups.delete_job(m_bk.group(1)):
                await self._send_json(writer, {"ok": False, "error": "Backup job not found"}, 404, "Not Found")
                return
            snap = await loop.run_in_executor(None, self.backups.snapshot, True)
            await loop.run_in_executor(None, self.alerts.evaluate, None, None, None, snap)
            await self._send_json(writer, {"ok": True, "backups": snap})
            return

        # ---------------- Power & Electricity Calculator ----------------
        if method == "GET" and path == "/api/power":
            await self._send_json(writer, self.power.snapshot())
            return

        if method == "POST" and path == "/api/power/config":
            payload = self._parse_json_body(body)
            if payload is None:
                await self._send_json(writer, {"ok": False, "error": "Invalid JSON"}, 400, "Bad Request")
                return
            snap = self.power.update_config(payload)
            await self._send_json(writer, {"ok": True, "power": snap})
            return

        # ---------------- Static Assets & SPA Routes ----------------
        if method in ("GET", "HEAD"):
            spa_routes = {
                "/", "/monitor", "/terminal", "/docker", "/logs", "/uptime", "/alerts", "/security",
                "/updates", "/hardware", "/network", "/connections", "/backups", "/power",
            }
            rel = "index.html" if path in spa_routes else path.lstrip("/")
            await self._serve_file(rel, writer, head_only=(method == "HEAD"))
            return

        await self._send_json(writer, {"error": "Not found"}, 404, "Not Found")

    async def _serve_file(self, rel: str, writer: asyncio.StreamWriter, head_only: bool = False) -> None:
        full_path = os.path.abspath(os.path.join(self.static_dir, rel))
        if not full_path.startswith(self.static_dir) or not os.path.isfile(full_path):
            await self._send_json(writer, {"error": "Not found"}, 404, "Not Found")
            return

        ext = os.path.splitext(full_path)[1].lower()
        ctype = MIME_OVERRIDES.get(ext) or mimetypes.guess_type(full_path)[0] or "application/octet-stream"
        with open(full_path, "rb") as fh:
            data = fh.read()
        await self._send_http(writer, 200, "OK", b"" if head_only else data, ctype)

    async def _handle_ws_terminal(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        headers: dict[str, str],
        query: dict[str, list[str]],
    ) -> None:
        key = headers.get("sec-websocket-key")
        if not key:
            await self._send_json(writer, {"error": "Missing Sec-WebSocket-Key"}, 400, "Bad Request")
            return
        accept = base64.b64encode(hashlib.sha1((key + WS_GUID).encode("utf-8")).digest()).decode("ascii")
        handshake = (
            "HTTP/1.1 101 Switching Protocols\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
        )
        writer.write(handshake.encode("utf-8"))
        await writer.drain()

        loop = asyncio.get_running_loop()
        out_queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()

        try:
            cols = int(query.get("cols", ["100"])[0])
            rows = int(query.get("rows", ["30"])[0])
        except ValueError:
            cols, rows = 100, 30

        container_id = (query.get("container", [""])[0] or "").strip()
        cmd: list[str] | None = None
        if container_id and re.match(r"^[a-zA-Z0-9_.-]+$", container_id) and self.docker.docker_bin:
            cmd = [
                self.docker.docker_bin, "exec", "-it", container_id,
                "sh", "-c", "command -v bash >/dev/null 2>&1 && exec bash || exec sh",
            ]

        def on_output(chunk: bytes) -> None:
            text = chunk.decode("utf-8", errors="replace")
            out_queue.put_nowait({"type": "output", "data": text})

        def on_exit(code: int) -> None:
            out_queue.put_nowait({"type": "exit", "code": code})
            out_queue.put_nowait(None)

        session = PtySession(loop, on_output, on_exit, cols=cols, rows=rows, command=cmd)
        try:
            session.start()
        except Exception as exc:
            msg = json.dumps({"type": "error", "message": f"Failed to start PTY: {exc}"}).encode("utf-8")
            writer.write(_ws_encode_frame(msg))
            await writer.drain()
            return

        meta = json.dumps({
            "type": "meta",
            "pid": session.pid,
            "shell": session.shell_name,
            "container": container_id or None,
            "cols": cols,
            "rows": rows,
        }).encode("utf-8")
        writer.write(_ws_encode_frame(meta))
        await writer.drain()

        async def _writer_loop() -> None:
            try:
                while True:
                    try:
                        item = await asyncio.wait_for(out_queue.get(), timeout=30.0)
                    except asyncio.TimeoutError:
                        writer.write(_ws_encode_frame(b"ping", 0x9))
                        await writer.drain()
                        continue
                    if item is None:
                        break
                    payload = json.dumps(item, separators=(",", ":")).encode("utf-8")
                    writer.write(_ws_encode_frame(payload, 0x1))
                    await writer.drain()
            except (ConnectionError, OSError, asyncio.CancelledError):
                pass

        writer_task = asyncio.create_task(_writer_loop())
        try:
            while not session.closed:
                frame = await _ws_read_frame(reader)
                if frame is None:
                    break
                opcode, payload = frame
                if opcode == 0x8:
                    break
                if opcode == 0x9:
                    writer.write(_ws_encode_frame(payload, 0xA))
                    await writer.drain()
                    continue
                if opcode in (0x1, 0x2):
                    try:
                        msg = json.loads(payload.decode("utf-8", errors="replace"))
                    except json.JSONDecodeError:
                        continue
                    mtype = msg.get("type")
                    if mtype == "input":
                        data = str(msg.get("data", ""))
                        session.write(data.encode("utf-8"))
                    elif mtype == "resize":
                        session.resize(int(msg.get("cols", 100)), int(msg.get("rows", 30)))
        finally:
            session.close()
            out_queue.put_nowait(None)
            writer_task.cancel()
            try:
                await writer_task
            except asyncio.CancelledError:
                pass
