"""Linux system telemetry collector using /proc, /sys, and standard library."""

from __future__ import annotations

import collections
import os
import platform
import pwd
import socket
import subprocess
import time
from typing import Any


def _read_text(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


def _parse_os_release() -> dict[str, str]:
    data: dict[str, str] = {}
    for line in _read_text("/etc/os-release").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        data[k.strip()] = v.strip().strip('"').strip("'")
    return data


def _parse_cpu_model() -> tuple[str, float]:
    model = platform.processor() or "Unknown CPU"
    mhz = 0.0
    for line in _read_text("/proc/cpuinfo").splitlines():
        if line.startswith("model name") and ":" in line:
            model = line.split(":", 1)[1].strip()
        elif line.startswith("cpu MHz") and ":" in line and mhz == 0.0:
            try:
                mhz = float(line.split(":", 1)[1].strip())
            except ValueError:
                pass
    return model, round(mhz, 1)


def _read_cpu_times() -> dict[str, tuple[int, ...]]:
    """Return {cpu_name: (user, nice, system, idle, iowait, irq, softirq, steal)}."""
    result: dict[str, tuple[int, ...]] = {}
    for line in _read_text("/proc/stat").splitlines():
        if not line.startswith("cpu"):
            continue
        parts = line.split()
        if len(parts) < 5:
            continue
        name = parts[0]
        vals = [int(x) for x in parts[1:9]]
        while len(vals) < 8:
            vals.append(0)
        result[name] = tuple(vals)
    return result


def _read_net_bytes() -> dict[str, dict[str, int]]:
    result: dict[str, dict[str, int]] = {}
    lines = _read_text("/proc/net/dev").splitlines()
    for line in lines[2:]:
        if ":" not in line:
            continue
        iface, rest = line.split(":", 1)
        iface = iface.strip()
        cols = rest.split()
        if len(cols) < 16:
            continue
        result[iface] = {
            "rx_bytes": int(cols[0]),
            "rx_packets": int(cols[1]),
            "rx_errs": int(cols[2]),
            "tx_bytes": int(cols[8]),
            "tx_packets": int(cols[9]),
            "tx_errs": int(cols[10]),
        }
    return result


def _read_disk_io() -> dict[str, tuple[int, int]]:
    """Return {device: (read_bytes, write_bytes)} for whole block devices."""
    result: dict[str, tuple[int, int]] = {}
    for line in _read_text("/proc/diskstats").splitlines():
        parts = line.split()
        if len(parts) < 14:
            continue
        dev = parts[2]
        # Skip loop, ram, dm-*, and partition numbers like sda1, nvme0n1p1
        if dev.startswith(("loop", "ram")):
            continue
        if (dev.startswith(("sd", "vd", "hd", "xvd")) and dev[-1].isdigit()):
            continue
        if dev.startswith("nvme") and "p" in dev.split("n", 1)[-1]:
            continue
        sectors_read = int(parts[5])
        sectors_written = int(parts[9])
        result[dev] = (sectors_read * 512, sectors_written * 512)
    return result


def _read_memory() -> dict[str, Any]:
    mem: dict[str, int] = {}
    for line in _read_text("/proc/meminfo").splitlines():
        if ":" not in line:
            continue
        key, val = line.split(":", 1)
        parts = val.strip().split()
        if parts:
            try:
                mem[key] = int(parts[0]) * 1024  # kB -> bytes
            except ValueError:
                pass

    total = mem.get("MemTotal", 0)
    available = mem.get("MemAvailable", mem.get("MemFree", 0))
    free = mem.get("MemFree", 0)
    buffers = mem.get("Buffers", 0)
    cached = mem.get("Cached", 0) + mem.get("SReclaimable", 0)
    used = max(0, total - available)
    percent = round((used / total) * 100, 1) if total > 0 else 0.0

    swap_total = mem.get("SwapTotal", 0)
    swap_free = mem.get("SwapFree", 0)
    swap_used = max(0, swap_total - swap_free)
    swap_percent = round((swap_used / swap_total) * 100, 1) if swap_total > 0 else 0.0

    return {
        "total": total,
        "used": used,
        "available": available,
        "free": free,
        "buffers": buffers,
        "cached": cached,
        "percent": percent,
        "swap_total": swap_total,
        "swap_used": swap_used,
        "swap_free": swap_free,
        "swap_percent": swap_percent,
    }


def _read_disks() -> list[dict[str, Any]]:
    ignore_fs = {
        "proc", "sysfs", "devtmpfs", "tmpfs", "devpts", "cgroup", "cgroup2",
        "pstore", "securityfs", "debugfs", "tracefs", "configfs", "fusectl",
        "mqueue", "hugetlbfs", "autofs", "squashfs", "overlay", "nsfs",
        "ramfs", "rpc_pipefs", "binfmt_misc", "efivarfs", "bpf", "selinuxfs",
    }
    seen_devs: set[str] = set()
    seen_mounts: set[str] = set()
    disks: list[dict[str, Any]] = []

    for line in _read_text("/proc/mounts").splitlines():
        parts = line.split()
        if len(parts) < 3:
            continue
        device, mountpoint, fstype = parts[0], parts[1], parts[2]
        mountpoint = mountpoint.replace("\\040", " ")
        if fstype in ignore_fs:
            continue
        if not device.startswith("/") and fstype not in ("zfs", "btrfs", "nfs", "nfs4", "cifs"):
            continue
        if mountpoint.startswith(("/proc", "/sys", "/dev", "/run/docker", "/var/lib/docker/overlay")):
            continue
        if device in seen_devs or mountpoint in seen_mounts:
            continue
        try:
            st = os.statvfs(mountpoint)
        except OSError:
            continue
        total = st.f_blocks * st.f_frsize
        if total == 0:
            continue
        avail = st.f_bavail * st.f_frsize
        free = st.f_bfree * st.f_frsize
        used = max(0, total - free)
        percent = round((used / total) * 100, 1) if total > 0 else 0.0
        seen_devs.add(device)
        seen_mounts.add(mountpoint)
        disks.append({
            "device": device,
            "mountpoint": mountpoint,
            "fstype": fstype,
            "total": total,
            "used": used,
            "available": avail,
            "percent": percent,
        })

    disks.sort(key=lambda d: (0 if d["mountpoint"] == "/" else 1, d["mountpoint"]))
    return disks


def _read_thermals() -> list[dict[str, Any]]:
    sensors: list[dict[str, Any]] = []
    tz_root = "/sys/class/thermal"
    if os.path.isdir(tz_root):
        for entry in sorted(os.listdir(tz_root)):
            if not entry.startswith("thermal_zone"):
                continue
            base = os.path.join(tz_root, entry)
            raw_temp = _read_text(os.path.join(base, "temp")).strip()
            if not raw_temp:
                continue
            try:
                temp_c = round(int(raw_temp) / 1000.0, 1)
            except ValueError:
                continue
            if temp_c < -50 or temp_c > 150:
                continue
            label = _read_text(os.path.join(base, "type")).strip() or entry
            sensors.append({
                "id": entry,
                "label": label,
                "temp_c": temp_c,
            })

    hwmon_root = "/sys/class/hwmon"
    if os.path.isdir(hwmon_root) and len(sensors) < 6:
        for entry in sorted(os.listdir(hwmon_root)):
            base = os.path.join(hwmon_root, entry)
            chip = _read_text(os.path.join(base, "name")).strip() or entry
            try:
                files = sorted(os.listdir(base))
            except OSError:
                continue
            for fname in files:
                if not (fname.startswith("temp") and fname.endswith("_input")):
                    continue
                raw_temp = _read_text(os.path.join(base, fname)).strip()
                try:
                    temp_c = round(int(raw_temp) / 1000.0, 1)
                except ValueError:
                    continue
                if temp_c < -50 or temp_c > 150:
                    continue
                prefix = fname[:-6]
                lbl = _read_text(os.path.join(base, f"{prefix}_label")).strip()
                label = f"{chip} {lbl}".strip() if lbl else chip
                sensors.append({
                    "id": f"{entry}_{prefix}",
                    "label": label,
                    "temp_c": temp_c,
                })
    return sensors[:12]


def _read_proc_jiffies() -> dict[int, int]:
    """Read cumulative utime+stime jiffies for all visible PIDs from /proc/[pid]/stat."""
    result: dict[int, int] = {}
    try:
        entries = os.listdir("/proc")
    except OSError:
        return result
    for entry in entries:
        if not entry.isdigit():
            continue
        pid = int(entry)
        raw = _read_text(f"/proc/{pid}/stat")
        if not raw:
            continue
        rparen = raw.rfind(")")
        if rparen == -1:
            continue
        fields = raw[rparen + 2 :].split()
        if len(fields) > 12:
            try:
                result[pid] = int(fields[11]) + int(fields[12])
            except ValueError:
                pass
    return result


def _read_processes(
    limit: int = 35,
    proc_cpu_map: dict[int, float] | None = None,
    cpu_count: int = 1,
) -> list[dict[str, Any]]:
    """Read live processes with normalized 0-100% real-time CPU utilization."""
    env = os.environ.copy()
    env["LC_ALL"] = "C"
    cores = max(1, cpu_count)
    try:
        out = subprocess.check_output(
            [
                "ps", "-eo", "pid,user:20,pcpu,pmem,rss,stat,etime,comm,args",
                "--no-headers",
            ],
            env=env,
            timeout=3,
            stderr=subprocess.DEVNULL,
            text=True,
        )
    except Exception:
        return _read_processes_proc_fallback(limit)

    procs: list[dict[str, Any]] = []
    for line in out.splitlines():
        parts = line.strip().split(None, 8)
        if len(parts) < 8:
            continue
        try:
            pid = int(parts[0])
            user = parts[1]
            raw_pcpu = float(parts[2])
            mem = float(parts[3])
            rss_kb = int(parts[4])
            state = parts[5]
            etime = parts[6]
            comm = parts[7]
            args = parts[8] if len(parts) > 8 else comm
        except ValueError:
            continue

        if proc_cpu_map is not None and pid in proc_cpu_map:
            cpu = proc_cpu_map[pid]
        else:
            # Fallback normalized across all CPU cores (Solaris mode: 0-100%)
            cpu = round(min(100.0, max(0.0, raw_pcpu / cores)), 1)

        procs.append({
            "pid": pid,
            "user": user,
            "cpu": cpu,
            "mem": min(100.0, max(0.0, mem)),
            "rss": rss_kb * 1024,
            "state": state,
            "etime": etime,
            "name": comm,
            "cmd": args[:160],
        })

    procs.sort(key=lambda p: (p["cpu"], p["mem"], p["rss"]), reverse=True)
    return procs[:limit]


def _read_processes_proc_fallback(limit: int = 35) -> list[dict[str, Any]]:
    procs: list[dict[str, Any]] = []
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        pid = int(entry)
        status = _read_text(f"/proc/{pid}/status")
        if not status:
            continue
        name = ""
        rss_kb = 0
        uid = 0
        state = "?"
        for line in status.splitlines():
            if line.startswith("Name:"):
                name = line.split(":", 1)[1].strip()
            elif line.startswith("State:"):
                state = line.split(":", 1)[1].strip()[:1]
            elif line.startswith("VmRSS:"):
                try:
                    rss_kb = int(line.split()[1])
                except (IndexError, ValueError):
                    pass
            elif line.startswith("Uid:"):
                try:
                    uid = int(line.split()[1])
                except (IndexError, ValueError):
                    pass
        try:
            user = pwd.getpwuid(uid).pw_name
        except KeyError:
            user = str(uid)
        cmdline = _read_text(f"/proc/{pid}/cmdline").replace("\x00", " ").strip() or name
        procs.append({
            "pid": pid,
            "user": user,
            "cpu": 0.0,
            "mem": 0.0,
            "rss": rss_kb * 1024,
            "state": state,
            "etime": "-",
            "name": name,
            "cmd": cmdline[:160],
        })
    procs.sort(key=lambda p: p["rss"], reverse=True)
    return procs[:limit]


class SystemMonitor:
    """Stateful collector computing delta rates and keeping rolling history."""

    def __init__(self, history_size: int = 60) -> None:
        self._history_size = history_size
        self._last_ts = time.monotonic()
        self._last_cpu = _read_cpu_times()
        self._last_proc_jiffies = _read_proc_jiffies()
        self._last_net = _read_net_bytes()
        self._last_disk_io = _read_disk_io()
        self._history: collections.deque[dict[str, Any]] = collections.deque(maxlen=history_size)

        os_rel = _parse_os_release()
        cpu_model, cpu_mhz = _parse_cpu_model()
        self._static_info = {
            "hostname": socket.gethostname(),
            "os": os_rel.get("PRETTY_NAME", f"{platform.system()} {platform.release()}"),
            "kernel": platform.release(),
            "arch": platform.machine(),
            "cpu_model": cpu_model,
            "cpu_mhz": cpu_mhz,
            "cpu_count": os.cpu_count() or 1,
            "python_version": platform.python_version(),
        }

    def sample(self) -> dict[str, Any]:
        now = time.monotonic()
        dt = max(0.05, now - self._last_ts)

        # CPU deltas
        cur_cpu = _read_cpu_times()
        cur_proc_jiffies = _read_proc_jiffies()
        cpu_total = {"percent": 0.0, "user": 0.0, "system": 0.0, "iowait": 0.0, "idle": 100.0}
        total_cpu_jiffies_delta = 0
        cores: list[dict[str, Any]] = []

        for name, cur in cur_cpu.items():
            prev = self._last_cpu.get(name)
            if prev is None:
                continue
            deltas = [max(0, c - p) for c, p in zip(cur, prev)]
            total_d = sum(deltas)
            if name == "cpu":
                total_cpu_jiffies_delta = total_d
            if total_d <= 0:
                pct = user_p = sys_p = iow_p = 0.0
                idle_p = 100.0
            else:
                idle_d = deltas[3] + deltas[4]
                pct = round(((total_d - idle_d) / total_d) * 100.0, 1)
                user_p = round(((deltas[0] + deltas[1]) / total_d) * 100.0, 1)
                sys_p = round(((deltas[2] + deltas[5] + deltas[6]) / total_d) * 100.0, 1)
                iow_p = round((deltas[4] / total_d) * 100.0, 1)
                idle_p = round((deltas[3] / total_d) * 100.0, 1)

            if name == "cpu":
                cpu_total = {
                    "percent": pct,
                    "user": user_p,
                    "system": sys_p,
                    "iowait": iow_p,
                    "idle": idle_p,
                }
            elif name.startswith("cpu") and name[3:].isdigit():
                cores.append({
                    "id": int(name[3:]),
                    "name": name,
                    "percent": pct,
                })
        cores.sort(key=lambda c: c["id"])

        # Per-process instantaneous CPU% normalized across all cores (0.0% - 100.0%)
        proc_cpu_map: dict[int, float] | None = None
        if total_cpu_jiffies_delta > 0:
            proc_cpu_map = {}
            for pid, jif in cur_proc_jiffies.items():
                prev_jif = self._last_proc_jiffies.get(pid)
                if prev_jif is not None:
                    dj = max(0, jif - prev_jif)
                    proc_cpu_map[pid] = round(min(100.0, (dj / total_cpu_jiffies_delta) * 100.0), 1)
        self._last_cpu = cur_cpu
        self._last_proc_jiffies = cur_proc_jiffies

        # Network deltas
        cur_net = _read_net_bytes()
        interfaces: list[dict[str, Any]] = []
        total_rx_rate = 0.0
        total_tx_rate = 0.0
        for iface, stats in cur_net.items():
            # Skip noisy ephemeral Docker veth* pairs (shown in Network Map instead)
            if iface.startswith("veth"):
                continue
            prev = self._last_net.get(iface, stats)
            rx_rate = max(0.0, (stats["rx_bytes"] - prev["rx_bytes"]) / dt)
            tx_rate = max(0.0, (stats["tx_bytes"] - prev["tx_bytes"]) / dt)
            if iface != "lo":
                total_rx_rate += rx_rate
                total_tx_rate += tx_rate
            interfaces.append({
                "name": iface,
                "rx_bytes": stats["rx_bytes"],
                "tx_bytes": stats["tx_bytes"],
                "rx_rate": round(rx_rate, 1),
                "tx_rate": round(tx_rate, 1),
                "rx_errs": stats["rx_errs"],
                "tx_errs": stats["tx_errs"],
            })
        interfaces.sort(key=lambda x: (1 if x["name"] == "lo" else 0, -(x["rx_bytes"] + x["tx_bytes"])))
        self._last_net = cur_net

        # Disk I/O deltas
        cur_dio = _read_disk_io()
        disk_read_rate = 0.0
        disk_write_rate = 0.0
        disk_io_devices: list[dict[str, Any]] = []
        for dev, (rb, wb) in cur_dio.items():
            prb, pwb = self._last_disk_io.get(dev, (rb, wb))
            rr = max(0.0, (rb - prb) / dt)
            wr = max(0.0, (wb - pwb) / dt)
            disk_read_rate += rr
            disk_write_rate += wr
            disk_io_devices.append({
                "device": dev,
                "read_rate": round(rr, 1),
                "write_rate": round(wr, 1),
                "read_total": rb,
                "write_total": wb,
            })
        self._last_disk_io = cur_dio
        self._last_ts = now

        # Uptime & Loadavg
        uptime_raw = _read_text("/proc/uptime").split()
        uptime_sec = float(uptime_raw[0]) if uptime_raw else 0.0

        load_raw = _read_text("/proc/loadavg").split()
        loadavg = {
            "1m": float(load_raw[0]) if len(load_raw) > 0 else 0.0,
            "5m": float(load_raw[1]) if len(load_raw) > 1 else 0.0,
            "15m": float(load_raw[2]) if len(load_raw) > 2 else 0.0,
            "tasks": load_raw[3] if len(load_raw) > 3 else "0/0",
        }

        memory = _read_memory()
        disks = _read_disks()
        thermals = _read_thermals()
        processes = _read_processes(35, proc_cpu_map=proc_cpu_map, cpu_count=self._static_info["cpu_count"])

        point = {
            "t": int(time.time()),
            "cpu": cpu_total["percent"],
            "mem": memory["percent"],
            "net_rx": round(total_rx_rate, 1),
            "net_tx": round(total_tx_rate, 1),
            "disk_r": round(disk_read_rate, 1),
            "disk_w": round(disk_write_rate, 1),
        }
        self._history.append(point)

        return {
            "timestamp": time.time(),
            "system": {
                **self._static_info,
                "uptime": int(uptime_sec),
                "loadavg": loadavg,
            },
            "cpu": {
                **cpu_total,
                "cores": cores,
            },
            "memory": memory,
            "disks": disks,
            "disk_io": {
                "read_rate": round(disk_read_rate, 1),
                "write_rate": round(disk_write_rate, 1),
                "devices": disk_io_devices,
            },
            "network": {
                "rx_rate": round(total_rx_rate, 1),
                "tx_rate": round(total_tx_rate, 1),
                "interfaces": interfaces,
            },
            "thermals": thermals,
            "processes": processes,
            "history": list(self._history),
        }
