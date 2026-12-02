"""Update Manager & Installed Software Versions (APT, Kernel, Core Tools & Docker Images)."""

from __future__ import annotations

import datetime
import json
import os
import platform
import re
import shutil
import subprocess
import time
from typing import Any

from .docker_mgr import DockerManager


KEY_PACKAGES = [
    "apache2", "docker-ce", "docker-ce-cli", "containerd.io", "openssh-server",
    "python3", "php8.2", "systemd", "openssl", "curl", "git", "rclone",
    "ufw", "fail2ban", "tailscale",
]


def _run_cmd(cmd: list[str], timeout: float = 6.0) -> tuple[int, str]:
    env = os.environ.copy()
    env["LC_ALL"] = "C"
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)
        return proc.returncode, proc.stdout
    except Exception:
        return 1, ""


def _read_text(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


class UpdatesManager:
    """Collects installed package versions, pending APT updates, Docker images, and update logs."""

    def __init__(self, docker: DockerManager) -> None:
        self.docker = docker
        self._cache_ts = 0.0
        self._cache_data: dict[str, Any] | None = None

    def _get_installed_packages(self) -> list[dict[str, str]]:
        rc, out = _run_cmd(
            ["dpkg-query", "-W", "-f=${Package}\t${Version}\t${Architecture}\t${Status}\n"],
            timeout=6.0,
        )
        if rc != 0:
            return []
        pkgs: list[dict[str, str]] = []
        for line in out.splitlines():
            parts = line.split("\t")
            if len(parts) < 4 or "installed" not in parts[3]:
                continue
            pkgs.append({
                "name": parts[0],
                "version": parts[1],
                "arch": parts[2],
            })
        pkgs.sort(key=lambda p: p["name"])
        return pkgs

    def _get_upgradable_packages(self, installed_map: dict[str, str]) -> list[dict[str, Any]]:
        upgradable: list[dict[str, Any]] = []
        rc, out = _run_cmd(["apt-get", "-s", "upgrade"], timeout=8.0)
        if rc != 0:
            return upgradable
        # Format: Inst pkg [oldver] (newver repo [arch])
        inst_re = re.compile(r"^Inst\s+(\S+)\s+(?:\[([^\]]+)\]\s+)?\(([^\s)]+)\s+([^)]*)\)")
        for line in out.splitlines():
            m = inst_re.match(line)
            if not m:
                continue
            name, cur_ver, cand_ver, repo = m.group(1), m.group(2) or installed_map.get(m.group(1), "-"), m.group(3), m.group(4)
            is_sec = "security" in repo.lower()
            upgradable.append({
                "name": name,
                "current": cur_ver,
                "candidate": cand_ver,
                "repo": repo.strip(),
                "security": is_sec,
            })
        upgradable.sort(key=lambda u: (0 if u["security"] else 1, u["name"]))
        return upgradable

    def _get_docker_images(self) -> list[dict[str, Any]]:
        images: list[dict[str, Any]] = []
        if self.docker._socket_available():
            try:
                st, raw = self.docker._api_request("GET", "/images/json", timeout=4.0)
                if st == 200:
                    data = json.loads(raw.decode("utf-8", errors="replace"))
                    for img in data:
                        tags = img.get("RepoTags") or ["<none>:<none>"]
                        repo_tag = tags[0]
                        repo, _, tag = repo_tag.rpartition(":")
                        if not repo:
                            repo, tag = repo_tag, "latest"
                        created = int(img.get("Created") or 0)
                        images.append({
                            "id": (img.get("Id") or "").replace("sha256:", "")[:12],
                            "repo": repo,
                            "tag": tag,
                            "tags": tags,
                            "size": int(img.get("Size") or 0),
                            "created": created,
                            "created_str": datetime.datetime.fromtimestamp(created).strftime("%Y-%m-%d") if created else "-",
                            "containers": int(img.get("Containers") or 0),
                        })
                    images.sort(key=lambda i: (i["repo"], i["tag"]))
                    return images
            except Exception:
                pass
        return images

    def _get_update_history(self) -> dict[str, Any]:
        # Recent dpkg upgrades
        recent_dpkg: list[dict[str, str]] = []
        for line in reversed(_read_text("/var/log/dpkg.log").splitlines()[-250:]):
            parts = line.split()
            if len(parts) >= 5 and parts[2] in ("upgrade", "install", "remove"):
                recent_dpkg.append({
                    "time": f"{parts[0]} {parts[1]}",
                    "action": parts[2],
                    "package": parts[3].split(":")[0],
                    "detail": " -> ".join(parts[4:6]),
                })
                if len(recent_dpkg) >= 30:
                    break

        # Docker auto-update script log if present
        dk_log_lines = _read_text("/var/log/docker-update.log").splitlines()[-30:]
        last_dk_run = ""
        for l in reversed(dk_log_lines):
            m = re.match(r"^(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})", l)
            if m:
                last_dk_run = m.group(1)
                break

        # Weekly cron check
        weekly_cron = _read_text("/etc/cron.d/weekly-system-update").strip()

        # APT lists timestamp
        apt_last_check = 0
        lists_dir = "/var/lib/apt/lists"
        if os.path.isdir(lists_dir):
            try:
                apt_last_check = int(os.path.getmtime(lists_dir))
            except OSError:
                pass

        return {
            "apt_last_check": apt_last_check,
            "recent_dpkg": recent_dpkg,
            "docker_update_last_run": last_dk_run,
            "docker_update_tail": "\n".join(dk_log_lines[-15:]),
            "weekly_cron": weekly_cron,
            "has_docker_update_script": os.path.isfile("/usr/local/bin/update-docker.sh"),
        }

    def invalidate_cache(self) -> None:
        self._cache_data = None
        self._cache_ts = 0.0

    def upgrade_packages(self, package: str | None = None, upgrade_all: bool = False, apt_update: bool = False) -> dict[str, Any]:
        """Run non-interactive APT upgrade via scoped passwordless sudo if configured."""
        env = os.environ.copy()
        env["LC_ALL"] = "C"
        env["DEBIAN_FRONTEND"] = "noninteractive"

        if apt_update:
            cmd = ["sudo", "-n", "/usr/bin/apt-get", "update"]
            target_label = "APT package lists"
        elif upgrade_all:
            cmd = ["sudo", "-n", "/usr/bin/apt-get", "upgrade", "-y"]
            target_label = "all pending packages"
        else:
            pkg = (package or "").strip()
            if not re.match(r"^[a-z0-9][a-z0-9+.:-]{0,127}$", pkg):
                return {"ok": False, "error": f"Invalid package name: {pkg}"}
            cmd = ["sudo", "-n", "/usr/bin/apt-get", "install", "-y", "--only-upgrade", "--", pkg]
            target_label = pkg

        try:
            proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=180, env=env)
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": f"Upgrade of {target_label} timed out after 180s"}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

        output = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
        low = output.lower()
        if proc.returncode != 0 and ("password is required" in low or "a password is required" in low or "mot de passe" in low or "not allowed" in low):
            return {
                "ok": False,
                "needs_sudoers": True,
                "package": package,
                "upgrade_all": upgrade_all,
                "error": "One-click APT updates require enabling scoped passwordless apt permissions (or running in Terminal).",
            }

        self.invalidate_cache()
        fresh = self.snapshot(force=True)
        if proc.returncode != 0:
            last_err = next((l.strip() for l in reversed(output.splitlines()) if l.strip()), f"apt-get exited {proc.returncode}")
            return {"ok": False, "error": last_err, "output": output[-4000:], "updates": fresh}

        return {
            "ok": True,
            "target": target_label,
            "output": output[-4000:],
            "updates": fresh,
        }

    def snapshot(self, force: bool = False, query: str = "") -> dict[str, Any]:
        now = time.monotonic()
        if force or self._cache_data is None or (now - self._cache_ts) > 15:
            installed = self._get_installed_packages()
            inst_map = {p["name"]: p["version"] for p in installed}
            upgradable = self._get_upgradable_packages(inst_map)
            images = self._get_docker_images()
            history = self._get_update_history()

            key_versions: list[dict[str, str]] = [
                {"name": "Linux Kernel", "version": platform.release()},
                {"name": "Python", "version": platform.python_version()},
            ]
            for pkg in KEY_PACKAGES:
                if pkg in inst_map:
                    key_versions.append({"name": pkg, "version": inst_map[pkg]})

            self._cache_data = {
                "summary": {
                    "installed_count": len(installed),
                    "upgradable_count": len(upgradable),
                    "security_count": sum(1 for u in upgradable if u["security"]),
                    "docker_images_count": len(images),
                    "kernel": platform.release(),
                    "reboot_required": os.path.isfile("/var/run/reboot-required"),
                },
                "key_versions": key_versions,
                "upgradable": upgradable,
                "installed_all": installed,
                "docker_images": images,
                "history": history,
            }
            self._cache_ts = now

        data = self._cache_data
        q = query.strip().lower()
        all_inst = data["installed_all"]
        if q:
            matched_inst = [p for p in all_inst if q in p["name"].lower() or q in p["version"].lower()][:150]
        else:
            matched_inst = all_inst[:150]

        return {
            "summary": data["summary"],
            "key_versions": data["key_versions"],
            "upgradable": data["upgradable"],
            "installed": matched_inst,
            "installed_total": len(all_inst),
            "docker_images": data["docker_images"],
            "history": data["history"],
        }
