#!/usr/bin/env python3
"""SENTINEL — Launch the System Monitor, Web Terminal & Docker Manager (or manage auth users)."""

from __future__ import annotations

import sys

from sentinel.cli import main

if __name__ == "__main__":
    sys.exit(main())
