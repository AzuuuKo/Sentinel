"""Docker container manager using Unix socket Engine API with CLI fallback."""

from __future__ import annotations

import concurrent.futures
import datetime
import http.client
import json
import os
import re
import shutil
import socket
import subprocess
import threading
import time
from typing import Any
from urllib.parse import quote, urlparse


DOCKER_SOCK = os.environ.get("DOCKER_SOCKET", "/var/run/docker.sock")

# Ports that are never browser web UIs
_NON_WEB_PORTS = {
    21, 22, 25, 53, 110, 143, 465, 587, 993, 995, 1080, 1433, 3306,
    5432, 5672, 6379, 6881, 8388, 9042, 11211, 25565, 25575, 27017, 51820,
}

# Common HTTP/HTTPS web UI ports (higher priority when a container exposes multiple ports)
_PREFERRED_WEB_PORTS = {
    80, 443, 3000, 5000, 5055, 7878, 8000, 8080, 8081, 8082, 8083, 8084,
    8085, 8086, 8088, 8090, 8091, 8095, 8096, 8112, 8219, 8443, 8789,
    8989, 9000, 9090, 9091, 9696,
}

_HTTPS_PORTS = {443, 8443, 9443}

# Containers/images that are background daemons, proxies, or DBs without a user Web UI
# (can still be given a Web UI via Docker labels or Sentinel custom URL overrides)
_NON_WEB_IMAGE_HINTS = (
    "gluetun", "cloudflared", "gotenberg", "cross-seed", "minecraft",
    "postgres", "mysql", "mariadb", "redis", "mongo", "memcached",
    "watchtower", "diun", "autoheal", "flaresolverr", "unbound",
    "wireguard", "tailscale", "fail2ban",
)

_ENV_PORT_KEYS = ("WEBUI_PORT", "UI_PORT", "WEB_PORT", "HTTPS_PORT", "HTTP_PORT", "PORT", "SERVER_PORT")


def _parse_env_list(env_list: list[str] | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for entry in env_list or []:
        if "=" in entry:
            k, v = entry.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def _parse_pihole_web_port(spec: str) -> tuple[int, str] | None:
    """Parse Pi-hole v6 FTLCONF_webserver_port like '8086s,[::]:8086s' or '80o,443os'."""
    candidates: list[tuple[int, str]] = []
    for raw_part in spec.split(","):
        part = raw_part.strip()
        if not part:
            continue
        # Strip optional bind host (IPv6 [::]:port or IPv4 ip:port)
        if "]:" in part:
            part = part.rsplit("]:", 1)[1]
        elif ":" in part:
            part = part.rsplit(":", 1)[1]
        m = re.match(r"^(\d+)([a-zA-Z]*)$", part)
        if not m:
            continue
        port = int(m.group(1))
        flags = m.group(2).lower()
        if 1 <= port <= 65535:
            scheme = "https" if "s" in flags else "http"
            candidates.append((port, scheme))
    if not candidates:
        return None
    # Deduplicate preserving order
    seen: set[tuple[int, str]] = set()
    uniq: list[tuple[int, str]] = []
    for c in candidates:
        if c not in seen:
            seen.add(c)
            uniq.append(c)
    return uniq[0]


def _parse_label_web_ui(labels: dict[str, str] | None) -> dict[str, Any] | None:
    """Extract an explicit Web UI URL or port hint from standard Docker labels."""
    if not labels:
        return None
    for key in ("sentinel.url", "sentinel.webui", "homepage.href", "net.unraid.docker.webui"):
        val = (labels.get(key) or "").strip()
        if not val:
            continue
        # Handle Unraid template syntax: http://[IP]:[PORT:8080]/admin
        unraid_m = re.match(r"^(https?)://\[IP\]:\[PORT:(\d+)\](.*)$", val, re.IGNORECASE)
        if unraid_m:
            return {
                "url": None,
                "scheme": unraid_m.group(1).lower(),
                "port": int(unraid_m.group(2)),
                "path": unraid_m.group(3) or "",
                "source": "label",
            }
        parsed = urlparse(val)
        if parsed.scheme in ("http", "https") and parsed.netloc and "[" not in parsed.netloc:
            return {
                "url": val,
                "scheme": parsed.scheme,
                "port": parsed.port,
                "path": parsed.path or "",
                "source": "label",
            }
    # Traefik router Host(`example.com`) label
    for k, v in labels.items():
        if k.startswith("traefik.http.routers.") and k.endswith(".rule"):
            hm = re.search(r"Host\([`'\"]([^`'\"]+)[`'\"]\)", str(v))
            if hm:
                host = hm.group(1).strip()
                if host:
                    return {
                        "url": f"https://{host}",
                        "scheme": "https",
                        "port": 443,
                        "path": "",
                        "source": "label",
                    }
    return None


def _is_non_web_container(name: str, image: str) -> bool:
    hay = f"{name} {image}".lower()
    return any(h in hay for h in _NON_WEB_IMAGE_HINTS)


def _discover_host_ips() -> list[dict[str, str]]:
    """Return non-loopback, non-Docker host IPv4 addresses categorized as vpn or lan."""
    ips: list[dict[str, str]] = []
    try:
        out = subprocess.check_output(["ip", "-j", "addr"], stderr=subprocess.DEVNULL, text=True, timeout=3.0)
        raw = json.loads(out)
        if isinstance(raw, list):
            for item in raw:
                ifname = item.get("ifname", "")
                if not ifname or ifname == "lo" or ifname.startswith(("docker", "br-", "veth", "virbr")):
                    continue
                kind = "vpn" if ifname.startswith(("tailscale", "wg", "tun", "zt")) else "lan"
                for a in item.get("addr_info") or []:
                    if a.get("family") == "inet":
                        ip = a.get("local", "")
                        if ip and not ip.startswith("127."):
                            ips.append({"iface": ifname, "ip": ip, "kind": kind})
    except Exception:
        pass
    order = {"vpn": 0, "lan": 1}
    ips.sort(key=lambda x: (order.get(x["kind"], 9), x["iface"], x["ip"]))
    return ips


def _parse_cloudflared_ingress(config_path: str, host_ip_set: set[str]) -> dict[int, list[str]]:
    """Parse a cloudflared YAML config file to map local target ports -> HTTPS hostnames."""
    routes: dict[int, list[str]] = {}
    try:
        with open(config_path, "r", encoding="utf-8", errors="replace") as fh:
            lines = fh.readlines()
    except OSError:
        return routes

    in_ingress = False
    cur_hostname: str | None = None
    for raw_line in lines:
        stripped = raw_line.split("#", 1)[0].strip()
        if not stripped:
            continue
        if stripped.startswith("ingress:"):
            in_ingress = True
            cur_hostname = None
            continue
        if not in_ingress:
            continue
        # Exit ingress block on next top-level key
        if not raw_line[0].isspace() and not stripped.startswith("-"):
            break
        if stripped.startswith("-"):
            cur_hostname = None
            stripped = stripped[1:].strip()
        if stripped.startswith("hostname:"):
            cur_hostname = stripped.split(":", 1)[1].strip().strip("\"'")
        elif stripped.startswith("service:") and cur_hostname:
            svc = stripped.split(":", 1)[1].strip().strip("\"'")
            parsed = urlparse(svc)
            if parsed.scheme in ("http", "https") and parsed.hostname and parsed.port:
                if parsed.hostname in ("127.0.0.1", "localhost") or parsed.hostname in host_ip_set:
                    url = f"https://{cur_hostname}"
                    bucket = routes.setdefault(int(parsed.port), [])
                    if url not in bucket:
                        bucket.append(url)
            cur_hostname = None
    return routes


class _UnixHTTPConnection(http.client.HTTPConnection):
    """HTTPConnection over a local Unix domain socket."""

    def __init__(self, socket_path: str, timeout: float = 8.0) -> None:
        super().__init__("localhost", timeout=timeout)
        self._socket_path = socket_path

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self._socket_path)
        self.sock = sock


def _parse_iso_timestamp(ts: str | None) -> float | None:
    if not ts or ts.startswith("0001-01-01"):
        return None
    # Trim nanoseconds to microseconds for Python 3.11 fromisoformat
    m = re.match(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d+))?(Z|[+-]\d{2}:\d{2})?$", ts.strip())
    if not m:
        return None
    base, frac, tz = m.group(1), m.group(2) or "", m.group(3) or "Z"
    frac = (frac + "000000")[:6]
    if tz == "Z":
        tz = "+00:00"
    try:
        dt = datetime.datetime.fromisoformat(f"{base}.{frac}{tz}")
        return dt.timestamp()
    except ValueError:
        return None


def _strip_docker_log_headers(raw: bytes) -> str:
    """Decode multiplexed Docker attach/logs stream frames if present."""
    if len(raw) < 8:
        return raw.decode("utf-8", errors="replace")
    # Check if stream starts with standard 8-byte multiplexed header (stream type 1 or 2, 3 zero bytes)
    if raw[0] in (0, 1, 2) and raw[1:4] == b"\x00\x00\x00":
        out: list[bytes] = []
        idx = 0
        n = len(raw)
        while idx + 8 <= n:
            if raw[idx] not in (0, 1, 2) or raw[idx + 1 : idx + 4] != b"\x00\x00\x00":
                out.append(raw[idx:])
                break
            size = int.from_bytes(raw[idx + 4 : idx + 8], "big")
            idx += 8
            out.append(raw[idx : idx + size])
            idx += size
        return b"".join(out).decode("utf-8", errors="replace")
    return raw.decode("utf-8", errors="replace")


def _calc_cpu_percent(stats: dict[str, Any]) -> float:
    try:
        cpu_stats = stats.get("cpu_stats", {})
        precpu_stats = stats.get("precpu_stats", {})
        cpu_delta = (
            cpu_stats.get("cpu_usage", {}).get("total_usage", 0)
            - precpu_stats.get("cpu_usage", {}).get("total_usage", 0)
        )
        sys_delta = cpu_stats.get("system_cpu_usage", 0) - precpu_stats.get("system_cpu_usage", 0)
        online_cpus = cpu_stats.get("online_cpus") or len(
            cpu_stats.get("cpu_usage", {}).get("percpu_usage") or [1]
        )
        if sys_delta > 0 and cpu_delta > 0:
            # Normalized to 0-100% of total host CPU capacity
            return round(min(100.0, (cpu_delta / sys_delta) * 100.0), 2)
    except Exception:
        pass
    return 0.0


def _calc_mem_stats(stats: dict[str, Any]) -> tuple[int, int, float]:
    try:
        mem = stats.get("memory_stats", {})
        usage = mem.get("usage", 0)
        cache = mem.get("stats", {}).get("inactive_file", mem.get("stats", {}).get("cache", 0))
        used = max(0, usage - cache)
        limit = mem.get("limit", 0)
        pct = round((used / limit) * 100.0, 2) if limit > 0 else 0.0
        return used, limit, pct
    except Exception:
        return 0, 0, 0.0


class DockerManager:
    """Manages Docker containers via Unix socket API or CLI fallback."""

    def __init__(self, socket_path: str = DOCKER_SOCK, data_dir: str | None = None) -> None:
        self.socket_path = socket_path
        self.data_dir = os.path.abspath(data_dir) if data_dir else None
        self.service_config_path = (
            os.path.join(self.data_dir, "docker_services.json") if self.data_dir else None
        )
        self.docker_bin = shutil.which("docker")
        self._stats_lock = threading.Lock()
        self._stats_cache: dict[str, tuple[float, int, int, float]] = {}
        self._stats_ts: float = 0.0
        self._stats_refreshing = False
        self._manual_lock = threading.Lock()
        self._manually_stopped: set[str] = set()
        self._cfg_lock = threading.Lock()
        self._service_config: dict[str, Any] = self._load_service_config()
        self._env_cache_lock = threading.Lock()
        self._host_ips_cache: list[dict[str, str]] = []
        self._host_ips_ts: float = 0.0
        self._tunnel_routes_cache: dict[int, list[str]] = {}
        self._tunnel_routes_ts: float = 0.0
        self._proxy_targets_cache: dict[str, dict[str, Any]] = {}
        self._proxy_targets_ts: float = 0.0
        self._fast_pool = concurrent.futures.ThreadPoolExecutor(max_workers=12, thread_name_prefix="sentinel-dk-fast")
        self._stats_pool = concurrent.futures.ThreadPoolExecutor(max_workers=24, thread_name_prefix="sentinel-dk-stat")

    def _load_service_config(self) -> dict[str, Any]:
        default: dict[str, Any] = {"base_host": "", "overrides": {}}
        if not self.service_config_path or not os.path.isfile(self.service_config_path):
            return default
        try:
            with open(self.service_config_path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if not isinstance(data, dict):
                return default
            base_host = str(data.get("base_host") or "").strip()
            raw_ov = data.get("overrides")
            overrides: dict[str, dict[str, Any]] = {}
            if isinstance(raw_ov, dict):
                for k, v in raw_ov.items():
                    if isinstance(k, str) and isinstance(v, dict):
                        entry: dict[str, Any] = {}
                        if v.get("url"):
                            entry["url"] = str(v["url"]).strip()
                        if v.get("hidden"):
                            entry["hidden"] = True
                        if entry:
                            overrides[k] = entry
            return {"base_host": base_host, "overrides": overrides}
        except Exception:
            return default

    def _save_service_config(self) -> None:
        if not self.service_config_path:
            return
        os.makedirs(os.path.dirname(self.service_config_path), exist_ok=True)
        tmp = f"{self.service_config_path}.tmp.{os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(self._service_config, fh, indent=2)
        os.replace(tmp, self.service_config_path)

    def get_service_config(self) -> dict[str, Any]:
        with self._cfg_lock:
            return {
                "base_host": self._service_config.get("base_host", ""),
                "overrides": {k: dict(v) for k, v in (self._service_config.get("overrides") or {}).items()},
            }

    def update_service_url_config(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Update global base_host or a single container's Web UI URL override."""
        if not isinstance(payload, dict):
            return {"ok": False, "error": "Invalid payload"}

        with self._cfg_lock:
            if "base_host" in payload and "container" not in payload:
                host = str(payload.get("base_host") or "").strip()
                if host and host not in ("__browser__", "__proxy__") and not re.match(r"^[a-zA-Z0-9._:\-\[\]]+$", host):
                    return {"ok": False, "error": "Invalid host or IP address"}
                self._service_config["base_host"] = host
                self._save_service_config()
                return {"ok": True, "service_config": self._service_config}

            container = str(payload.get("container") or "").strip()
            if not container:
                return {"ok": False, "error": "Missing container name"}

            overrides = self._service_config.setdefault("overrides", {})
            if payload.get("reset"):
                overrides.pop(container, None)
            elif payload.get("hidden"):
                overrides[container] = {"hidden": True}
            else:
                url = str(payload.get("url") or "").strip()
                if not url:
                    overrides.pop(container, None)
                elif url.startswith("/svc/") and ".." not in url:
                    overrides[container] = {"url": url}
                else:
                    parsed = urlparse(url)
                    if parsed.scheme not in ("http", "https") or not parsed.netloc:
                        return {"ok": False, "error": "URL must start with http://, https://, or /svc/"}
                    overrides[container] = {"url": url}

            self._save_service_config()
            snap = {
                "base_host": self._service_config.get("base_host", ""),
                "overrides": {k: dict(v) for k, v in overrides.items()},
            }
            return {"ok": True, "service_config": snap}

    def _get_host_ips(self) -> list[dict[str, str]]:
        now = time.monotonic()
        with self._env_cache_lock:
            if self._host_ips_cache and (now - self._host_ips_ts) < 60.0:
                return list(self._host_ips_cache)
        ips = _discover_host_ips()
        with self._env_cache_lock:
            self._host_ips_cache = ips
            self._host_ips_ts = now
        return list(ips)

    def _get_tunnel_routes(self, inspect_map: dict[str, dict[str, Any]], host_ips: list[dict[str, str]]) -> dict[int, list[str]]:
        now = time.monotonic()
        with self._env_cache_lock:
            if (now - self._tunnel_routes_ts) < 60.0 and self._tunnel_routes_ts > 0:
                return {p: list(urls) for p, urls in self._tunnel_routes_cache.items()}

        host_ip_set = {x["ip"] for x in host_ips if x.get("ip")}
        routes: dict[int, list[str]] = {}
        for insp in inspect_map.values():
            if not insp:
                continue
            cname = str(insp.get("Name") or "").lstrip("/").lower()
            image = str((insp.get("Config") or {}).get("Image") or "").lower()
            if "cloudflared" not in cname and "cloudflared" not in image:
                continue
            st = (insp.get("State") or {}).get("Status", "").lower()
            if st and st != "running":
                continue

            # Determine config path inside container from Cmd/Args
            cmd_parts = list((insp.get("Config") or {}).get("Cmd") or []) + list(insp.get("Args") or [])
            cfg_in_container = "/etc/cloudflared/config.yml"
            for idx, arg in enumerate(cmd_parts):
                if arg == "--config" and idx + 1 < len(cmd_parts):
                    cfg_in_container = cmd_parts[idx + 1]
                    break
                if isinstance(arg, str) and arg.startswith("--config="):
                    cfg_in_container = arg.split("=", 1)[1]
                    break

            cfg_dir = os.path.dirname(cfg_in_container) or "/etc/cloudflared"
            cfg_base = os.path.basename(cfg_in_container) or "config.yml"
            for mnt in insp.get("Mounts") or []:
                dst = (mnt.get("Destination") or "").rstrip("/")
                src = mnt.get("Source") or ""
                if not src or not dst:
                    continue
                candidate: str | None = None
                if dst == cfg_in_container and os.path.isfile(src):
                    candidate = src
                elif dst == cfg_dir.rstrip("/") and os.path.isdir(src):
                    for fn in (cfg_base, "config.yml", "config.yaml"):
                        p = os.path.join(src, fn)
                        if os.path.isfile(p):
                            candidate = p
                            break
                if candidate:
                    parsed = _parse_cloudflared_ingress(candidate, host_ip_set)
                    for port, urls in parsed.items():
                        bucket = routes.setdefault(port, [])
                        for u in urls:
                            if u not in bucket:
                                bucket.append(u)

        with self._env_cache_lock:
            self._tunnel_routes_cache = routes
            self._tunnel_routes_ts = now
        return {p: list(urls) for p, urls in routes.items()}

    def _enrich_containers_web_ui(
        self,
        containers: list[dict[str, Any]],
        inspect_map: dict[str, dict[str, Any]],
        raw_tcp_ports_by_cid: dict[str, list[tuple[int, int]]],
    ) -> tuple[list[dict[str, str]], str, dict[str, Any]]:
        """Attach smartly discovered or user-configured Web UI endpoints to every container."""
        host_ips = self._get_host_ips()
        svc_cfg = self.get_service_config()
        overrides = svc_cfg.get("overrides") or {}
        saved_base_host = svc_cfg.get("base_host") or ""
        default_base_host = saved_base_host or (host_ips[0]["ip"] if host_ips else "")
        tunnel_routes = self._get_tunnel_routes(inspect_map, host_ips)
        proxy_targets: dict[str, dict[str, Any]] = {}

        # Lookup maps for resolving `network_mode: container:<id_or_name>`
        cid_by_ref: dict[str, str] = {}
        name_by_cid: dict[str, str] = {}
        for c in containers:
            cid = c["id"]
            cname = c["name"]
            name_by_cid[cid] = cname
            cid_by_ref[cid] = cid
            cid_by_ref[c["short_id"]] = cid
            cid_by_ref[cname] = cid

        # Pass 1: find containers sharing another container's network stack (e.g. qbittorrent -> gluetun)
        shared_matches: dict[str, tuple[int, int, str]] = {}  # child_cid -> (pub_port, priv_port, parent_name)
        claimed_parent_ports: set[tuple[str, int]] = set()
        for c in containers:
            cid = c["id"]
            insp = inspect_map.get(cid, {})
            net_mode = str((insp.get("HostConfig") or {}).get("NetworkMode") or "")
            if not net_mode.startswith("container:"):
                continue
            ref = net_mode.split(":", 1)[1].strip()
            parent_cid = cid_by_ref.get(ref)
            if not parent_cid:
                # Try prefix match on full container ID
                for full_id in name_by_cid:
                    if full_id.startswith(ref):
                        parent_cid = full_id
                        break
            if not parent_cid:
                continue
            parent_ports = raw_tcp_ports_by_cid.get(parent_cid, [])
            if not parent_ports:
                continue

            env = _parse_env_list((insp.get("Config") or {}).get("Env"))
            env_ports: list[int] = []
            for k in _ENV_PORT_KEYS:
                if k in env and env[k].isdigit():
                    env_ports.append(int(env[k]))

            chosen: tuple[int, int] | None = None
            # 1. Exact match against child's WEBUI_PORT / PORT env var
            for ep in env_ports:
                for pub, priv in parent_ports:
                    if priv == ep or pub == ep:
                        chosen = (pub, priv)
                        break
                if chosen:
                    break
            # 2. Otherwise pick preferred web port from parent that isn't a non-web port
            if not chosen:
                web_ports = [(pub, priv) for pub, priv in parent_ports if pub not in _NON_WEB_PORTS and priv not in _NON_WEB_PORTS]
                for pub, priv in web_ports:
                    if priv in _PREFERRED_WEB_PORTS or pub in _PREFERRED_WEB_PORTS:
                        chosen = (pub, priv)
                        break
                if not chosen and web_ports:
                    chosen = web_ports[0]

            if chosen:
                shared_matches[cid] = (chosen[0], chosen[1], name_by_cid.get(parent_cid, ref[:12]))
                claimed_parent_ports.add((parent_cid, chosen[0]))

        # Pass 2: compute web_ui and candidate endpoints for every container
        for c in containers:
            cid = c["id"]
            cname = c["name"]
            image = c.get("image", "")
            insp = inspect_map.get(cid, {})
            cfg = insp.get("Config") or {}
            env = _parse_env_list(cfg.get("Env"))
            labels = cfg.get("Labels") or {}
            net_mode = str((insp.get("HostConfig") or {}).get("NetworkMode") or "")
            ov = overrides.get(cname) or {}

            candidates: list[dict[str, Any]] = []
            seen_cand: set[str] = set()

            def _add_cand(item: dict[str, Any]) -> None:
                key = item.get("url") or f"{item.get('scheme')}://{item.get('port')}{item.get('path', '')}"
                if key not in seen_cand:
                    seen_cand.add(key)
                    candidates.append(item)

            # 1. Label-derived UI
            label_ui = _parse_label_web_ui(labels)
            if label_ui:
                _add_cand(label_ui)

            # 2. Auto-detect port-based endpoint(s)
            is_non_web = _is_non_web_container(cname, image)
            detected_ports: list[tuple[int, int, str, str, str]] = []  # (pub, priv, scheme, path, source, via?)
            via_name = ""

            if cid in shared_matches:
                pub, priv, via_name = shared_matches[cid]
                scheme = "https" if priv in _HTTPS_PORTS or pub in _HTTPS_PORTS else "http"
                detected_ports.append((pub, priv, scheme, "", "shared_network"))
            elif net_mode == "host":
                is_pihole = "pihole" in cname.lower() or "pihole" in image.lower()
                path = "/admin" if is_pihole else ""
                if "FTLCONF_webserver_port" in env:
                    parsed_ph = _parse_pihole_web_port(env["FTLCONF_webserver_port"])
                    if parsed_ph:
                        p_num, p_scheme = parsed_ph
                        detected_ports.append((p_num, p_num, p_scheme, path, "host_env"))
                if not detected_ports:
                    for k in _ENV_PORT_KEYS:
                        if k in env and env[k].isdigit():
                            p_num = int(env[k])
                            if 1 <= p_num <= 65535 and p_num not in _NON_WEB_PORTS:
                                p_scheme = "https" if ("HTTPS" in k or p_num in _HTTPS_PORTS) else "http"
                                detected_ports.append((p_num, p_num, p_scheme, path, "host_env"))
                                break
                if not detected_ports and is_pihole:
                    detected_ports.append((80, 80, "http", "/admin", "host_env"))
            else:
                raw_ports = [
                    (pub, priv)
                    for pub, priv in raw_tcp_ports_by_cid.get(cid, [])
                    if (cid, pub) not in claimed_parent_ports
                    and pub not in _NON_WEB_PORTS
                    and priv not in _NON_WEB_PORTS
                ]
                # Sort: env-matching port first, then preferred web ports, then ascending
                env_port_set = {int(env[k]) for k in _ENV_PORT_KEYS if k in env and env[k].isdigit()}

                def _port_rank(pair: tuple[int, int]) -> tuple[int, int, int]:
                    pub, priv = pair
                    r_env = 0 if (priv in env_port_set or pub in env_port_set) else 1
                    r_pref = 0 if (priv in _PREFERRED_WEB_PORTS or pub in _PREFERRED_WEB_PORTS) else 1
                    return (r_env, r_pref, pub)

                raw_ports.sort(key=_port_rank)
                for pub, priv in raw_ports:
                    scheme = "https" if (priv in _HTTPS_PORTS or pub in _HTTPS_PORTS) else "http"
                    path = "/admin" if ("pihole" in cname.lower() or "pihole" in image.lower()) else ""
                    detected_ports.append((pub, priv, scheme, path, "port"))

            # Add tunnel HTTPS, Sentinel Proxy, and direct port candidates (unless non-web daemon)
            proxy_url: str | None = None
            if detected_ports:
                p_pub, _p_priv, p_scheme, p_path, _p_src = detected_ports[0]
                clean_path = p_path.rstrip("/")
                proxy_url = f"/svc/{quote(cname, safe='')}{clean_path}/"
                proxy_targets[cname] = {
                    "name": cname,
                    "scheme": p_scheme,
                    "port": int(p_pub),
                    "path": clean_path,
                    "state": c.get("state", "unknown"),
                }

            if not is_non_web:
                for pub, _priv, _scheme, _path, _src in detected_ports:
                    for t_url in tunnel_routes.get(pub, []):
                        _add_cand({
                            "url": t_url,
                            "scheme": "https",
                            "port": pub,
                            "path": "",
                            "source": "tunnel",
                        })
                for pub, _priv, scheme, path, src in detected_ports:
                    entry: dict[str, Any] = {
                        "url": None,
                        "scheme": scheme,
                        "port": pub,
                        "path": path,
                        "source": src,
                    }
                    if via_name:
                        entry["via"] = via_name
                    _add_cand(entry)
                if proxy_url and detected_ports:
                    p_pub, _p_priv, p_scheme, p_path, _p_src = detected_ports[0]
                    p_entry: dict[str, Any] = {
                        "url": proxy_url,
                        "scheme": p_scheme,
                        "port": p_pub,
                        "path": p_path,
                        "source": "proxy",
                    }
                    if via_name:
                        p_entry["via"] = via_name
                    _add_cand(p_entry)

            # Resolve final primary web_ui
            web_ui: dict[str, Any] | None = None
            web_ui_hidden = bool(ov.get("hidden"))
            web_ui_custom = bool(ov.get("url"))

            if web_ui_hidden:
                web_ui = None
            elif web_ui_custom:
                u = ov["url"]
                pu = urlparse(u)
                web_ui = {
                    "url": u,
                    "scheme": pu.scheme or "http",
                    "port": pu.port,
                    "path": pu.path or "",
                    "source": "custom",
                }
            elif candidates:
                web_ui = dict(candidates[0])

            c["web_ui"] = web_ui
            c["web_ui_candidates"] = candidates[:8]
            c["web_ui_hidden"] = web_ui_hidden
            c["web_ui_custom"] = web_ui_custom
            c["proxy_url"] = proxy_url if not is_non_web else None

        with self._env_cache_lock:
            self._proxy_targets_cache = proxy_targets
            self._proxy_targets_ts = time.monotonic()

        return host_ips, default_base_host, svc_cfg

    def get_proxy_target(self, container_name: str) -> dict[str, Any] | None:
        """Resolve a container name to its local 127.0.0.1 upstream port/scheme for ServiceProxy."""
        now = time.monotonic()
        with self._env_cache_lock:
            if (now - self._proxy_targets_ts) < 10.0 and container_name in self._proxy_targets_cache:
                return dict(self._proxy_targets_cache[container_name])
        # Refresh container metadata once if cache is stale or missing
        self.list_containers(include_stats=False)
        with self._env_cache_lock:
            target = self._proxy_targets_cache.get(container_name)
            return dict(target) if target else None

    def _fetch_one_inspect(self, cid: str) -> tuple[str, dict[str, Any]]:
        try:
            st, raw = self._api_request("GET", f"/containers/{cid}/json", timeout=2.5)
            if st == 200:
                return cid, json.loads(raw.decode("utf-8", errors="replace"))
        except Exception:
            pass
        return cid, {}

    def _fetch_one_stat(self, cid: str) -> tuple[str, tuple[float, int, int, float] | None]:
        try:
            st, raw = self._api_request("GET", f"/containers/{cid}/stats?stream=false", timeout=3.0)
            if st == 200:
                st_json = json.loads(raw.decode("utf-8", errors="replace"))
                cpu_pct = _calc_cpu_percent(st_json)
                mem_used, mem_limit, mem_pct = _calc_mem_stats(st_json)
                return cid, (cpu_pct, mem_used, mem_limit, mem_pct)
        except Exception:
            pass
        return cid, None

    def refresh_stats_cache(self, running_ids: list[str] | None = None) -> None:
        """Refresh CPU/RAM stats for all running containers concurrently in the background."""
        if not self._socket_available():
            return
        with self._stats_lock:
            if self._stats_refreshing:
                return
            self._stats_refreshing = True
        try:
            if running_ids is None:
                st, raw = self._api_request("GET", "/containers/json?all=false&size=false", timeout=3.0)
                if st != 200:
                    return
                running_ids = [c.get("Id", "") for c in json.loads(raw.decode("utf-8", errors="replace")) if c.get("Id")]
            if not running_ids:
                with self._stats_lock:
                    self._stats_cache.clear()
                    self._stats_ts = time.monotonic()
                return

            futures = [self._stats_pool.submit(self._fetch_one_stat, cid) for cid in running_ids[:40]]
            updated: dict[str, tuple[float, int, int, float]] = {}
            for fut in concurrent.futures.as_completed(futures, timeout=6.0):
                try:
                    cid, res = fut.result()
                    if res is not None:
                        updated[cid] = res
                except Exception:
                    pass
            with self._stats_lock:
                self._stats_cache = updated
                self._stats_ts = time.monotonic()
        except Exception:
            pass
        finally:
            with self._stats_lock:
                self._stats_refreshing = False

    def _socket_available(self) -> bool:
        return os.path.exists(self.socket_path) and os.access(self.socket_path, os.R_OK | os.W_OK)

    def _api_request(
        self,
        method: str,
        path: str,
        timeout: float = 8.0,
        body: bytes | None = None,
    ) -> tuple[int, bytes]:
        conn = _UnixHTTPConnection(self.socket_path, timeout=timeout)
        try:
            headers = {"Host": "localhost"}
            if body is not None:
                headers["Content-Type"] = "application/json"
            conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            data = resp.read()
            return resp.status, data
        finally:
            conn.close()

    def _run_cli(self, args: list[str], timeout: float = 12.0) -> tuple[int, str, str]:
        if not self.docker_bin:
            return 127, "", "Docker CLI not found in PATH"
        env = os.environ.copy()
        env["LC_ALL"] = "C"
        try:
            proc = subprocess.run(
                [self.docker_bin, *args],
                capture_output=True,
                text=True,
                timeout=timeout,
                env=env,
            )
            return proc.returncode, proc.stdout, proc.stderr
        except subprocess.TimeoutExpired:
            return 124, "", "Docker CLI command timed out"
        except Exception as exc:
            return 1, "", str(exc)

    def _diagnostic_error(self, detail: str) -> dict[str, Any]:
        hint = (
            "Ensure the Docker daemon is running (`sudo systemctl start docker`) "
            "and your user has access to `/var/run/docker.sock` (`sudo usermod -aG docker $USER`)."
        )
        if not os.path.exists(self.socket_path):
            hint = (
                f"Socket `{self.socket_path}` was not found in this environment. "
                "Start the Docker daemon on the host or set `DOCKER_SOCKET` / `DOCKER_HOST`."
            )
        return {
            "available": False,
            "error": detail.strip() or "Cannot connect to Docker daemon",
            "hint": hint,
            "engine": {},
            "summary": {"total": 0, "running": 0, "paused": 0, "stopped": 0, "images": 0},
            "containers": [],
        }

    def list_containers(self, include_stats: bool = True) -> dict[str, Any]:
        if self._socket_available():
            try:
                return self._list_via_socket(include_stats=include_stats)
            except Exception as exc:
                # Fall through to CLI in case DOCKER_HOST is set externally
                last_err = str(exc)
        else:
            last_err = f"Cannot access {self.socket_path}"

        if self.docker_bin:
            res = self._list_via_cli(include_stats=include_stats)
            if res.get("available"):
                return res
            last_err = res.get("error") or last_err

        return self._diagnostic_error(last_err)

    def _list_via_socket(self, include_stats: bool = True) -> dict[str, Any]:
        status, raw = self._api_request("GET", "/containers/json?all=true&size=false", timeout=4.0)
        if status != 200:
            raise RuntimeError(f"Docker API returned HTTP {status}: {raw.decode('utf-8', 'replace')}")
        raw_list = json.loads(raw.decode("utf-8", errors="replace"))

        # Fetch engine info + all container inspects IN PARALLEL (typically < 60ms total!)
        def _fetch_info() -> dict[str, Any]:
            try:
                ist, iraw = self._api_request("GET", "/info", timeout=2.5)
                if ist == 200:
                    info = json.loads(iraw.decode("utf-8", errors="replace"))
                    return {
                        "version": info.get("ServerVersion", ""),
                        "images": info.get("Images", 0),
                        "driver": info.get("Driver", ""),
                        "os": info.get("OperatingSystem", ""),
                        "cpus": info.get("NCPU", 0),
                        "mem_total": info.get("MemTotal", 0),
                    }
            except Exception:
                pass
            return {}

        info_fut = self._fast_pool.submit(_fetch_info)
        inspect_futs = [self._fast_pool.submit(self._fetch_one_inspect, item.get("Id", "")) for item in raw_list if item.get("Id")]

        running_ids = [
            item.get("Id", "")
            for item in raw_list
            if (item.get("State") or "").lower() == "running" and item.get("Id")
        ]

        # Trigger non-blocking background stats refresh if cache is stale (> 5s)
        if include_stats and running_ids:
            with self._stats_lock:
                stale = (time.monotonic() - self._stats_ts) > 5.0
                busy = self._stats_refreshing
            if stale and not busy:
                threading.Thread(target=self.refresh_stats_cache, args=(running_ids,), daemon=True).start()

        inspect_map: dict[str, dict[str, Any]] = {}
        for fut in concurrent.futures.as_completed(inspect_futs, timeout=4.0):
            try:
                cid, insp = fut.result()
                inspect_map[cid] = insp
            except Exception:
                pass

        try:
            engine = info_fut.result(timeout=2.5)
        except Exception:
            engine = {}

        with self._stats_lock:
            stats_snap = dict(self._stats_cache)

        now = time.time()
        containers: list[dict[str, Any]] = []
        raw_tcp_ports_by_cid: dict[str, list[tuple[int, int]]] = {}
        running_count = paused_count = stopped_count = 0

        for item in raw_list:
            cid = item.get("Id", "")
            short_id = cid[:12]
            names = [n.lstrip("/") for n in item.get("Names", [])]
            name = names[0] if names else short_id
            state = (item.get("State") or "unknown").lower()
            status_text = item.get("Status") or state
            created_ts = float(item.get("Created") or 0)

            if state == "running":
                running_count += 1
            elif state == "paused":
                paused_count += 1
            else:
                stopped_count += 1

            insp = inspect_map.get(cid, {})
            st_obj = insp.get("State", {})
            started_ts = _parse_iso_timestamp(st_obj.get("StartedAt"))
            finished_ts = _parse_iso_timestamp(st_obj.get("FinishedAt"))
            exit_code = st_obj.get("ExitCode")
            oom_killed = bool(st_obj.get("OOMKilled", False))
            state_error = str(st_obj.get("Error") or "")
            # Docker retains stale Health.Status="unhealthy" after a clean stop; only meaningful while running
            health = (st_obj.get("Health") or {}).get("Status", "") if state == "running" else ""
            restart_count = insp.get("RestartCount", 0)
            restart_policy = (insp.get("HostConfig", {}).get("RestartPolicy") or {}).get("Name", "")

            c_keys = {k for k in (cid, short_id, name) if k}
            with self._manual_lock:
                if state == "running":
                    self._manually_stopped.difference_update(c_keys)
                    manually_stopped = False
                else:
                    manually_stopped = bool(self._manually_stopped & c_keys)

            if state == "running" and cid in stats_snap:
                cpu_pct, mem_used, mem_limit, mem_pct = stats_snap[cid]
            else:
                cpu_pct, mem_used, mem_limit, mem_pct = 0.0, 0, 0, 0.0

            ports: list[str] = []
            tcp_pairs: list[tuple[int, int]] = []
            seen_tcp: set[tuple[int, int]] = set()
            for p in item.get("Ports", []):
                priv = p.get("PrivatePort")
                pub = p.get("PublicPort")
                proto = p.get("Type", "tcp")
                ip = p.get("IP", "")
                if pub:
                    prefix = f"{ip}:" if ip and ip not in ("0.0.0.0", "::") else ""
                    entry = f"{prefix}{pub}->{priv}/{proto}"
                    if str(proto).lower() == "tcp" and priv is not None:
                        pair = (int(pub), int(priv))
                        if pair not in seen_tcp:
                            seen_tcp.add(pair)
                            tcp_pairs.append(pair)
                else:
                    entry = f"{priv}/{proto}"
                if entry not in ports:
                    ports.append(entry)
            if tcp_pairs:
                raw_tcp_ports_by_cid[cid] = tcp_pairs

            nets_obj = (item.get("NetworkSettings") or {}).get("Networks") or {}
            networks = [
                {"name": nname, "ip": (ndata or {}).get("IPAddress", "")}
                for nname, ndata in nets_obj.items()
            ]

            lifetime_sec = 0
            if state in ("running", "paused") and started_ts:
                lifetime_sec = max(0, int(now - started_ts))
            elif created_ts:
                lifetime_sec = max(0, int(now - created_ts))

            containers.append({
                "id": cid,
                "short_id": short_id,
                "name": name,
                "image": item.get("Image", ""),
                "command": item.get("Command", ""),
                "state": state,
                "status": status_text,
                "health": health,
                "created": int(created_ts),
                "started_at": int(started_ts) if started_ts else None,
                "finished_at": int(finished_ts) if finished_ts else None,
                "lifetime_seconds": lifetime_sec,
                "age_seconds": max(0, int(now - created_ts)) if created_ts else 0,
                "exit_code": exit_code,
                "oom_killed": oom_killed,
                "state_error": state_error,
                "manually_stopped": manually_stopped,
                "restart_count": restart_count,
                "restart_policy": restart_policy,
                "ports": ports,
                "networks": networks,
                "mounts_count": len(item.get("Mounts") or []),
                "cpu_percent": cpu_pct,
                "mem_used": mem_used,
                "mem_limit": mem_limit,
                "mem_percent": mem_pct,
            })

        host_ips, default_base_host, svc_cfg = self._enrich_containers_web_ui(
            containers, inspect_map, raw_tcp_ports_by_cid
        )

        return {
            "available": True,
            "mode": "socket",
            "engine": engine,
            "host_ips": host_ips,
            "default_base_host": default_base_host,
            "service_config": svc_cfg,
            "summary": {
                "total": len(containers),
                "running": running_count,
                "paused": paused_count,
                "stopped": stopped_count,
                "images": engine.get("images", 0),
            },
            "containers": containers,
        }

    def _list_via_cli(self, include_stats: bool = True) -> dict[str, Any]:
        rc, out, err = self._run_cli(["ps", "-a", "--no-trunc", "--format", "{{json .}}"])
        if rc != 0:
            return self._diagnostic_error(err or out or "docker ps failed")

        stats_map: dict[str, dict[str, Any]] = {}
        if include_stats:
            src, sout, _ = self._run_cli(["stats", "--no-stream", "--no-trunc", "--format", "{{json .}}"], timeout=6.0)
            if src == 0:
                for line in sout.splitlines():
                    try:
                        s = json.loads(line)
                        stats_map[s.get("ID", "")[:12]] = s
                    except json.JSONDecodeError:
                        pass

        containers: list[dict[str, Any]] = []
        inspect_map: dict[str, dict[str, Any]] = {}
        raw_tcp_ports_by_cid: dict[str, list[tuple[int, int]]] = {}
        running_count = paused_count = stopped_count = 0
        now = time.time()

        for line in out.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            cid = item.get("ID", "")
            short_id = cid[:12]
            state = (item.get("State") or "unknown").lower()
            if state == "running":
                running_count += 1
            elif state == "paused":
                paused_count += 1
            else:
                stopped_count += 1

            st = stats_map.get(short_id, {})
            cpu_pct = 0.0
            try:
                cpu_pct = float(str(st.get("CPUPerc", "0")).replace("%", "").strip() or 0)
            except ValueError:
                pass
            mem_pct = 0.0
            try:
                mem_pct = float(str(st.get("MemPerc", "0")).replace("%", "").strip() or 0)
            except ValueError:
                pass

            ports_raw = item.get("Ports", "")
            ports = [p.strip() for p in ports_raw.split(",") if p.strip()]
            tcp_pairs_cli: list[tuple[int, int]] = []
            for p_str in ports:
                pm = re.search(r":(\d+)->(\d+)/tcp\b", p_str)
                if pm:
                    pair = (int(pm.group(1)), int(pm.group(2)))
                    if pair not in tcp_pairs_cli:
                        tcp_pairs_cli.append(pair)
            if tcp_pairs_cli:
                raw_tcp_ports_by_cid[cid] = tcp_pairs_cli
            nets_raw = item.get("Networks", "")
            networks = [{"name": n.strip(), "ip": ""} for n in nets_raw.split(",") if n.strip()]

            # Try inspecting StartedAt for exact lifetime
            started_ts = None
            created_ts = None
            exit_code = None
            oom_killed = False
            state_error = ""
            restart_count = 0
            restart_policy = ""
            health = ""
            irc, iout, _ = self._run_cli(["inspect", cid], timeout=3.0)
            if irc == 0:
                try:
                    insp = json.loads(iout)[0]
                    inspect_map[cid] = insp
                    st_obj = insp.get("State", {})
                    created_ts = _parse_iso_timestamp(insp.get("Created"))
                    started_ts = _parse_iso_timestamp(st_obj.get("StartedAt"))
                    exit_code = st_obj.get("ExitCode")
                    oom_killed = bool(st_obj.get("OOMKilled", False))
                    state_error = str(st_obj.get("Error") or "")
                    health = (st_obj.get("Health") or {}).get("Status", "") if state == "running" else ""
                    restart_count = insp.get("RestartCount", 0)
                    restart_policy = (insp.get("HostConfig", {}).get("RestartPolicy") or {}).get("Name", "")
                except Exception:
                    pass

            cname = item.get("Names", short_id)
            c_keys = {k for k in (cid, short_id, cname) if k}
            with self._manual_lock:
                if state == "running":
                    self._manually_stopped.difference_update(c_keys)
                    manually_stopped = False
                else:
                    manually_stopped = bool(self._manually_stopped & c_keys)

            lifetime_sec = 0
            if state in ("running", "paused") and started_ts:
                lifetime_sec = max(0, int(now - started_ts))
            elif created_ts:
                lifetime_sec = max(0, int(now - created_ts))

            containers.append({
                "id": cid,
                "short_id": short_id,
                "name": cname,
                "image": item.get("Image", ""),
                "command": item.get("Command", "").strip('"'),
                "state": state,
                "status": item.get("Status", state),
                "health": health,
                "created": int(created_ts) if created_ts else 0,
                "started_at": int(started_ts) if started_ts else None,
                "finished_at": None,
                "lifetime_seconds": lifetime_sec,
                "age_seconds": max(0, int(now - created_ts)) if created_ts else 0,
                "exit_code": exit_code,
                "oom_killed": oom_killed,
                "state_error": state_error,
                "manually_stopped": manually_stopped,
                "restart_count": restart_count,
                "restart_policy": restart_policy,
                "ports": ports,
                "networks": networks,
                "mounts_count": len([m for m in item.get("Mounts", "").split(",") if m.strip()]),
                "cpu_percent": cpu_pct,
                "mem_used": 0,
                "mem_limit": 0,
                "mem_percent": mem_pct,
            })

        host_ips, default_base_host, svc_cfg = self._enrich_containers_web_ui(
            containers, inspect_map, raw_tcp_ports_by_cid
        )

        return {
            "available": True,
            "mode": "cli",
            "engine": {},
            "host_ips": host_ips,
            "default_base_host": default_base_host,
            "service_config": svc_cfg,
            "summary": {
                "total": len(containers),
                "running": running_count,
                "paused": paused_count,
                "stopped": stopped_count,
                "images": 0,
            },
            "containers": containers,
        }

    def container_action(self, container_id: str, action: str, force: bool = False) -> dict[str, Any]:
        allowed = {"start", "stop", "restart", "pause", "unpause", "remove"}
        if action not in allowed:
            return {"ok": False, "error": f"Unsupported action: {action}"}
        safe_id = re.sub(r"[^a-zA-Z0-9_.-]", "", container_id)
        if not safe_id:
            return {"ok": False, "error": "Invalid container ID"}

        if self._socket_available():
            try:
                if action == "remove":
                    q = "?force=true" if force else ""
                    st, raw = self._api_request("DELETE", f"/containers/{quote(safe_id)}{q}", timeout=15.0)
                elif action in ("stop", "restart"):
                    st, raw = self._api_request("POST", f"/containers/{quote(safe_id)}/{action}?t=5", timeout=15.0)
                else:
                    st, raw = self._api_request("POST", f"/containers/{quote(safe_id)}/{action}", timeout=12.0)
                if st in (200, 204, 304):
                    if action in ("stop", "remove", "pause"):
                        with self._stats_lock:
                            self._stats_cache.pop(safe_id, None)
                        with self._manual_lock:
                            self._manually_stopped.add(safe_id)
                            self._manually_stopped.add(safe_id[:12])
                    elif action in ("start", "restart", "unpause"):
                        with self._manual_lock:
                            self._manually_stopped.discard(safe_id)
                            self._manually_stopped.discard(safe_id[:12])
                    return {"ok": True, "action": action, "id": safe_id}
                msg = raw.decode("utf-8", errors="replace")
                try:
                    msg = json.loads(msg).get("message", msg)
                except Exception:
                    pass
                return {"ok": False, "error": msg or f"Docker returned HTTP {st}"}
            except Exception as exc:
                return {"ok": False, "error": str(exc)}

        cli_args = ["rm", "-f", safe_id] if (action == "remove" and force) else (
            ["rm", safe_id] if action == "remove" else [action, safe_id]
        )
        rc, out, err = self._run_cli(cli_args, timeout=20.0)
        if rc == 0:
            if action in ("stop", "remove", "pause"):
                with self._manual_lock:
                    self._manually_stopped.add(safe_id)
                    self._manually_stopped.add(safe_id[:12])
            elif action in ("start", "restart", "unpause"):
                with self._manual_lock:
                    self._manually_stopped.discard(safe_id)
                    self._manually_stopped.discard(safe_id[:12])
            return {"ok": True, "action": action, "id": safe_id, "output": out.strip()}
        return {"ok": False, "error": (err or out).strip() or f"docker {action} failed"}

    def container_logs(self, container_id: str, tail: int = 200) -> dict[str, Any]:
        safe_id = re.sub(r"[^a-zA-Z0-9_.-]", "", container_id)
        tail = max(10, min(2000, tail))
        if not safe_id:
            return {"ok": False, "error": "Invalid container ID"}

        if self._socket_available():
            try:
                st, raw = self._api_request(
                    "GET",
                    f"/containers/{quote(safe_id)}/logs?stdout=true&stderr=true&timestamps=true&tail={tail}",
                    timeout=8.0,
                )
                if st == 200:
                    return {"ok": True, "id": safe_id, "logs": _strip_docker_log_headers(raw)}
                return {"ok": False, "error": raw.decode("utf-8", errors="replace")}
            except Exception as exc:
                return {"ok": False, "error": str(exc)}

        rc, out, err = self._run_cli(["logs", "--timestamps", "--tail", str(tail), safe_id], timeout=10.0)
        if rc == 0:
            return {"ok": True, "id": safe_id, "logs": out + ("\n" + err if err else "")}
        return {"ok": False, "error": (err or out).strip() or "Failed to fetch logs"}

    def container_inspect(self, container_id: str) -> dict[str, Any]:
        safe_id = re.sub(r"[^a-zA-Z0-9_.-]", "", container_id)
        if not safe_id:
            return {"ok": False, "error": "Invalid container ID"}

        if self._socket_available():
            try:
                st, raw = self._api_request("GET", f"/containers/{quote(safe_id)}/json", timeout=6.0)
                if st == 200:
                    return {"ok": True, "id": safe_id, "inspect": json.loads(raw.decode("utf-8", errors="replace"))}
                return {"ok": False, "error": raw.decode("utf-8", errors="replace")}
            except Exception as exc:
                return {"ok": False, "error": str(exc)}

        rc, out, err = self._run_cli(["inspect", safe_id], timeout=8.0)
        if rc == 0:
            try:
                data = json.loads(out)
                return {"ok": True, "id": safe_id, "inspect": data[0] if isinstance(data, list) and data else data}
            except json.JSONDecodeError as exc:
                return {"ok": False, "error": str(exc)}
        return {"ok": False, "error": (err or out).strip() or "Failed to inspect container"}
