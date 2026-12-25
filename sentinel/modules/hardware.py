"""Material / Hardware Inventory (CPU, Motherboard/BIOS, RAM, Physical Drives, PCI & USB)."""

from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
from typing import Any


def _read_text(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def _run_cmd(cmd: list[str], timeout: float = 5.0) -> str:
    env = os.environ.copy()
    env["LC_ALL"] = "C"
    try:
        return subprocess.check_output(cmd, stderr=subprocess.DEVNULL, text=True, timeout=timeout, env=env)
    except Exception:
        return ""


def _read_dmi() -> dict[str, str]:
    dmi_root = "/sys/class/dmi/id"
    fields = [
        "sys_vendor", "product_name", "product_family", "product_version",
        "board_vendor", "board_name", "board_version",
        "bios_vendor", "bios_version", "bios_date", "chassis_type",
    ]
    out: dict[str, str] = {}
    for f in fields:
        val = _read_text(os.path.join(dmi_root, f))
        if val and val.lower() not in ("to be filled by o.e.m.", "default string", "not specified", "none"):
            out[f] = val
    chassis_map = {
        "3": "Desktop", "4": "Low Profile Desktop", "6": "Mini Tower", "7": "Tower",
        "9": "Laptop", "10": "Notebook", "13": "All-in-One", "17": "Main Server Chassis",
        "23": "Rack Mount Chassis", "35": "Mini PC",
    }
    if "chassis_type" in out:
        out["chassis_label"] = chassis_map.get(out["chassis_type"], f"Type {out['chassis_type']}")
    return out


def _read_cpu_inventory() -> dict[str, Any]:
    info: dict[str, Any] = {
        "model": platform.processor() or "Unknown",
        "vendor": "",
        "arch": platform.machine(),
        "cores": os.cpu_count() or 1,
        "physical_cores": 0,
        "threads_per_core": 1,
        "sockets": 1,
        "mhz_cur": "",
        "mhz_min": "",
        "mhz_max": "",
        "l1d": "",
        "l1i": "",
        "l2": "",
        "l3": "",
        "virtualization": "",
        "flags": [],
    }
    raw = _run_cmd(["lscpu", "-J"])
    if raw:
        try:
            items = json.loads(raw).get("lscpu", [])
            kv = {x.get("field", "").rstrip(":").lower(): x.get("data", "") for x in items}
            info["model"] = kv.get("model name", info["model"])
            info["vendor"] = kv.get("vendor id", "")
            info["arch"] = kv.get("architecture", info["arch"])
            info["cores"] = int(kv.get("cpu(s)", info["cores"]) or info["cores"])
            cps = int(kv.get("core(s) per socket", "0") or 0)
            socks = int(kv.get("socket(s)", "1") or 1)
            info["sockets"] = socks
            info["physical_cores"] = cps * socks if cps else info["cores"]
            info["threads_per_core"] = int(kv.get("thread(s) per core", "1") or 1)
            info["mhz_max"] = kv.get("cpu max mhz", "")
            info["mhz_min"] = kv.get("cpu min mhz", "")
            info["mhz_cur"] = kv.get("cpu mhz", "")
            info["l1d"] = kv.get("l1d cache", "")
            info["l1i"] = kv.get("l1i cache", "")
            info["l2"] = kv.get("l2 cache", "")
            info["l3"] = kv.get("l3 cache", "")
            info["virtualization"] = kv.get("virtualization", "")
        except Exception:
            pass

    # Extract notable flags & current MHz from /proc/cpuinfo
    notable = {"vmx", "svm", "aes", "avx", "avx2", "avx512f", "sse4_2", "sha_ni", "lm", "rdrand"}
    for line in _read_text("/proc/cpuinfo").splitlines():
        if line.startswith("flags") and ":" in line and not info["flags"]:
            all_f = set(line.split(":", 1)[1].split())
            info["flags"] = sorted(all_f & notable)
        elif line.startswith("cpu MHz") and ":" in line and not info["mhz_cur"]:
            info["mhz_cur"] = line.split(":", 1)[1].strip()
    return info


def _read_ram_inventory() -> dict[str, Any]:
    mem: dict[str, int] = {}
    for line in _read_text("/proc/meminfo").splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        p = v.strip().split()
        if p:
            try:
                mem[k] = int(p[0]) * 1024
            except ValueError:
                pass
    return {
        "total": mem.get("MemTotal", 0),
        "available": mem.get("MemAvailable", 0),
        "swap_total": mem.get("SwapTotal", 0),
        "cached": mem.get("Cached", 0),
        "buffers": mem.get("Buffers", 0),
        "hugepages_total": mem.get("HugePages_Total", 0) // 1024,
        "modules": _read_dmidecode_memory(),
    }


def _read_dmidecode_memory() -> list[dict[str, str]]:
    """Read DIMM details if dmidecode is accessible (usually requires root)."""
    if not shutil.which("dmidecode"):
        return []
    out = _run_cmd(["dmidecode", "-t", "memory"], timeout=3.0)
    if not out:
        return []
    modules: list[dict[str, str]] = []
    cur: dict[str, str] = {}
    for line in out.splitlines():
        s = line.strip()
        if s.startswith("Memory Device"):
            if cur.get("size") and "no module" not in cur["size"].lower():
                modules.append(cur)
            cur = {}
        elif ":" in s:
            k, v = s.split(":", 1)
            k = k.strip().lower()
            v = v.strip()
            if k in ("size", "type", "speed", "manufacturer", "locator", "form factor"):
                cur[k.replace(" ", "_")] = v
    if cur.get("size") and "no module" not in cur["size"].lower():
        modules.append(cur)
    return modules


def _read_storage_drives() -> list[dict[str, Any]]:
    raw = _run_cmd(["lsblk", "-J", "-b", "-o", "NAME,MODEL,VENDOR,SERIAL,SIZE,ROTA,TRAN,TYPE,MOUNTPOINT,FSTYPE"])
    if not raw:
        return []
    try:
        devs = json.loads(raw).get("blockdevices", [])
    except json.JSONDecodeError:
        return []

    drives: list[dict[str, Any]] = []
    for d in devs:
        if d.get("type") != "disk":
            continue
        tran = (d.get("tran") or "").upper()
        rota = d.get("rota")
        if tran == "NVME":
            media = "NVMe SSD"
        elif rota in (False, 0, "0"):
            media = "SSD"
        elif rota in (True, 1, "1"):
            media = "HDD"
        else:
            media = "Disk"

        parts = []
        for ch in d.get("children") or []:
            parts.append({
                "name": ch.get("name", ""),
                "size": int(ch.get("size") or 0),
                "fstype": ch.get("fstype") or "-",
                "mountpoint": ch.get("mountpoint") or "",
            })

        drives.append({
            "name": f"/dev/{d.get('name', '')}",
            "model": (d.get("model") or "Unknown Drive").strip(),
            "vendor": (d.get("vendor") or "").strip(),
            "serial": (d.get("serial") or "").strip(),
            "size": int(d.get("size") or 0),
            "media": media,
            "transport": tran or "SATA",
            "partitions": parts,
        })
    return drives


def _read_pci_usb() -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    pci: list[dict[str, str]] = []
    raw_pci = _run_cmd(["lspci"])
    for line in raw_pci.splitlines():
        m = re.match(r"^([0-9a-fA-F:.]+)\s+([^:]+):\s+(.+)$", line.strip())
        if not m:
            continue
        slot, cls, desc = m.group(1), m.group(2).strip(), m.group(3).strip()
        cl = cls.lower()
        cat = "Other"
        if any(k in cl for k in ("vga", "display", "3d", "graphics")):
            cat = "GPU"
        elif any(k in cl for k in ("ethernet", "network", "wireless", "wi-fi")):
            cat = "Network"
        elif any(k in cl for k in ("sata", "nvme", "raid", "storage", "ide", "ahci")):
            cat = "Storage"
        elif "audio" in cl:
            cat = "Audio"
        elif "usb" in cl:
            cat = "USB Controller"
        pci.append({"slot": slot, "category": cat, "class": cls, "device": desc})

    usb: list[dict[str, str]] = []
    raw_usb = _run_cmd(["lsusb"])
    for line in raw_usb.splitlines():
        m = re.match(r"^Bus\s+(\d+)\s+Device\s+(\d+):\s+ID\s+([0-9a-fA-F:]+)\s*(.*)$", line.strip())
        if m:
            desc = m.group(4).strip() or "USB Device"
            if "root hub" in desc.lower():
                continue
            usb.append({"bus": m.group(1), "device": m.group(2), "id": m.group(3), "name": desc})
    return pci, usb


class HardwareInventory:
    """Collects static & semi-static system material inventory."""

    def snapshot(self) -> dict[str, Any]:
        dmi = _read_dmi()
        cpu = _read_cpu_inventory()
        ram = _read_ram_inventory()
        drives = _read_storage_drives()
        pci, usb = _read_pci_usb()
        gpus = [p for p in pci if p["category"] == "GPU"]
        nics = [p for p in pci if p["category"] == "Network"]
        return {
            "motherboard": dmi,
            "cpu": cpu,
            "ram": ram,
            "drives": drives,
            "gpus": gpus,
            "nics": nics,
            "pci": pci,
            "usb": usb,
        }
