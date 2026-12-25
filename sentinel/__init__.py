"""SENTINEL — Zero-dependency Linux System Observatory, Web Terminal & Docker Fleet Manager."""

from .core.auth import AuthManager
from .core.server import SentinelServer
from .paths import DataLayout, default_data_dir

__all__ = ["AuthManager", "DataLayout", "SentinelServer", "default_data_dir"]
