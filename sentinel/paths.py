"""Centralized filesystem paths, atomic JSON storage, and legacy migration for SENTINEL."""

from __future__ import annotations

import json
import os
import shutil
from typing import Any


PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_STATIC_DIR = os.path.join(PROJECT_ROOT, "static")

# Mapping: legacy filename -> (subdir under data_dir, new filename, optional chmod mode)
LEGACY_FILE_MAP: dict[str, tuple[str, str, int | None]] = {
    # Configs & credentials
    "auth.json": ("config", "auth.json", 0o600),
    "alerts_config.json": ("config", "alerts.json", None),
    "backups_config.json": ("config", "backups.json", None),
    "docker_services.json": ("config", "docker_services.json", None),
    "notifications_config.json": ("config", "notifications.json", 0o600),
    "power_config.json": ("config", "power.json", None),
    "uptime_monitors.json": ("config", "uptime_monitors.json", None),
    # Runtime state, history, sessions & local stores
    ".sessions.json": ("state", "sessions.json", 0o600),
    "auth_audit.json": ("state", "auth_audit.json", 0o600),
    "alerts_history.json": ("state", "alerts_history.json", None),
    "power_history.json": ("state", "power_history.json", None),
    "uptime_history.json": ("state", "uptime_history.json", None),
    "antigravity_local_store.json": ("state", "antigravity_store.json", 0o600),
}


def default_data_dir(root_dir: str | None = None) -> str:
    """Resolve the default runtime data directory (env SENTINEL_DATA_DIR or <root>/data)."""
    env_dir = os.environ.get("SENTINEL_DATA_DIR", "").strip()
    if env_dir:
        return os.path.abspath(os.path.expanduser(env_dir))
    return os.path.abspath(os.path.join(root_dir or PROJECT_ROOT, "data"))


class DataLayout:
    """Structured runtime storage layout under a single data directory.

    Layout:
        <data_dir>/
            config/   # User configurations & credentials
            state/    # Runtime history, sessions, audit logs & stores
    """

    def __init__(self, data_dir: str) -> None:
        self.root = os.path.abspath(data_dir)
        self.config_dir = os.path.join(self.root, "config")
        self.state_dir = os.path.join(self.root, "state")

    def ensure_dirs(self) -> None:
        os.makedirs(self.config_dir, exist_ok=True)
        os.makedirs(self.state_dir, exist_ok=True)

    def config_file(self, filename: str) -> str:
        return os.path.join(self.config_dir, filename)

    def state_file(self, filename: str) -> str:
        return os.path.join(self.state_dir, filename)


def atomic_write_json(
    path: str,
    data: Any,
    *,
    mode: int | None = None,
    indent: int = 2,
    ensure_ascii: bool = True,
) -> None:
    """Atomically write JSON to disk, creating parent directories and applying permissions."""
    abs_path = os.path.abspath(path)
    parent = os.path.dirname(abs_path)
    if parent:
        os.makedirs(parent, exist_ok=True)

    tmp = f"{abs_path}.tmp.{os.getpid()}"
    try:
        if mode is not None:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(data, fh, indent=indent, ensure_ascii=ensure_ascii)
            except Exception:
                try:
                    os.close(fd)
                except OSError:
                    pass
                raise
        else:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=indent, ensure_ascii=ensure_ascii)
        os.replace(tmp, abs_path)
        if mode is not None:
            try:
                os.chmod(abs_path, mode)
            except OSError:
                pass
    except Exception:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        raise


def _move_file(src: str, dst: str, mode: int | None = None) -> None:
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    try:
        os.replace(src, dst)
    except OSError:
        shutil.move(src, dst)
    if mode is not None:
        try:
            os.chmod(dst, mode)
        except OSError:
            pass


def migrate_legacy_files(legacy_dir: str, data_dir: str) -> list[tuple[str, str]]:
    """Migrate legacy root-level JSON files into <data_dir>/config and <data_dir>/state.

    Safe across restarts:
    - If target does not exist, moves the legacy file into place.
    - If both exist and the legacy file is strictly newer and non-empty (e.g. written by
      a previous running process right before restart), atomically promotes it to target.
    - If both exist and target is already up-to-date, removes the stale legacy duplicate
      only when their contents are identical.
    """
    layout = DataLayout(data_dir)
    layout.ensure_dirs()
    moved: list[tuple[str, str]] = []

    search_dirs: list[str] = []
    for cand in (os.path.abspath(legacy_dir), layout.root):
        if cand not in search_dirs and os.path.isdir(cand):
            search_dirs.append(cand)

    for src_dir in search_dirs:
        for legacy_name, (subdir, new_name, mode) in LEGACY_FILE_MAP.items():
            src = os.path.join(src_dir, legacy_name)
            if not os.path.isfile(src):
                continue
            dst = layout.config_file(new_name) if subdir == "config" else layout.state_file(new_name)
            if os.path.abspath(src) == os.path.abspath(dst):
                continue
            try:
                if not os.path.exists(dst):
                    _move_file(src, dst, mode)
                    moved.append((src, dst))
                else:
                    src_stat = os.stat(src)
                    dst_stat = os.stat(dst)
                    if src_stat.st_size > 0 and src_stat.st_mtime > dst_stat.st_mtime:
                        _move_file(src, dst, mode)
                        moved.append((src, dst))
                    elif src_stat.st_size == dst_stat.st_size:
                        with open(src, "rb") as f1, open(dst, "rb") as f2:
                            if f1.read() == f2.read():
                                os.remove(src)
            except OSError:
                continue

    return moved
