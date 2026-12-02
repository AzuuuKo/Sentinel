#!/usr/bin/env python3
"""SENTINEL — Launch the System Monitor, Web Terminal & Docker Manager."""

from __future__ import annotations

import argparse
import asyncio
import os
import signal
import sys

from sentinel.server import SentinelServer


async def _serve(host: str, port: int) -> None:
    root = os.path.dirname(os.path.abspath(__file__))
    static_dir = os.path.join(root, "static")
    server = SentinelServer(static_dir=static_dir, host=host, port=port)
    await server.start()

    print(
        f"\033[95mSENTINEL\033[0m observatory listening on \033[96mhttp://{host}:{port}\033[0m\n"
        f"  • Monitor:  http://127.0.0.1:{port}/\n"
        f"  • Terminal: http://127.0.0.1:{port}/terminal\n"
        f"  • Docker:   http://127.0.0.1:{port}/docker\n"
        "Press Ctrl+C to stop.",
        flush=True,
    )

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    await stop_event.wait()
    print("\nShutting down SENTINEL...", flush=True)
    await server.stop()


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the SENTINEL system monitoring web interface.")
    parser.add_argument("--host", default=os.environ.get("SENTINEL_HOST", "0.0.0.0"), help="Bind address (default: 0.0.0.0)")
    parser.add_argument("--port", type=int, default=int(os.environ.get("SENTINEL_PORT", "8080")), help="Port (default: 8080)")
    args = parser.parse_args()

    try:
        asyncio.run(_serve(args.host, args.port))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
