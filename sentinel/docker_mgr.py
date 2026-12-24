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
from urllib.parse import quote


DOCKER_SOCK = os.environ.get("DOCKER_SOCKET", "/var/run/docker.sock")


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

    def __init__(self, socket_path: str = DOCKER_SOCK) -> None:
        self.socket_path = socket_path
        self.docker_bin = shutil.which("docker")
        self._stats_lock = threading.Lock()
        self._stats_cache: dict[str, tuple[float, int, int, float]] = {}
        self._stats_ts: float = 0.0
        self._stats_refreshing = False
        self._manual_lock = threading.Lock()
        self._manually_stopped: set[str] = set()
        self._fast_pool = concurrent.futures.ThreadPoolExecutor(max_workers=12, thread_name_prefix="sentinel-dk-fast")
        self._stats_pool = concurrent.futures.ThreadPoolExecutor(max_workers=24, thread_name_prefix="sentinel-dk-stat")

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
            for p in item.get("Ports", []):
                priv = p.get("PrivatePort")
                pub = p.get("PublicPort")
                proto = p.get("Type", "tcp")
                ip = p.get("IP", "")
                if pub:
                    prefix = f"{ip}:" if ip and ip not in ("0.0.0.0", "::") else ""
                    entry = f"{prefix}{pub}->{priv}/{proto}"
                else:
                    entry = f"{priv}/{proto}"
                if entry not in ports:
                    ports.append(entry)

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

        return {
            "available": True,
            "mode": "socket",
            "engine": engine,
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

        return {
            "available": True,
            "mode": "cli",
            "engine": {},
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
