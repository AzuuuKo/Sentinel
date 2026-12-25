"""Unified CLI entrypoint for SENTINEL server and user account management."""

from __future__ import annotations

import argparse
import asyncio
import getpass
import os
import signal
import sys
from typing import Sequence

from .core.auth import AuthManager
from .core.server import SentinelServer
from .paths import DEFAULT_STATIC_DIR, PROJECT_ROOT, default_data_dir, migrate_legacy_files


async def _serve(host: str, port: int, data_dir: str | None = None) -> None:
    server = SentinelServer(
        static_dir=DEFAULT_STATIC_DIR,
        host=host,
        port=port,
        data_dir=data_dir,
    )
    await server.start()

    print(
        f"\033[95mSENTINEL\033[0m observatory listening on \033[96mhttp://{host}:{port}\033[0m\n"
        f"  • Monitor:  http://127.0.0.1:{port}/\n"
        f"  • Terminal: http://127.0.0.1:{port}/terminal\n"
        f"  • Docker:   http://127.0.0.1:{port}/docker\n"
        f"  • Data dir: {server.data_dir}\n"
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


def _run_auth_cli(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="sentinel auth",
        description="Manage SENTINEL web login users.",
    )
    parser.add_argument(
        "--data-dir",
        default=None,
        help="Runtime data directory (default: $SENTINEL_DATA_DIR or ./data)",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_set = sub.add_parser("set-user", help="Create or update a user password")
    p_set.add_argument("username", help="Username to create or update")

    p_del = sub.add_parser("delete", help="Delete a user")
    p_del.add_argument("username", help="Username to remove")

    sub.add_parser("list", help="List configured usernames")

    args = parser.parse_args(argv)
    resolved_data_dir = os.path.abspath(args.data_dir or default_data_dir(PROJECT_ROOT))
    migrate_legacy_files(PROJECT_ROOT, resolved_data_dir)
    auth = AuthManager(resolved_data_dir)

    if args.cmd == "list":
        users = auth.list_users()
        if not users:
            print("No users configured yet (web first-time setup is enabled).")
        else:
            for user in users:
                print(user)
        return 0

    if args.cmd == "delete":
        if auth.delete_user(args.username):
            print(f"Deleted user '{args.username}'.")
            return 0
        print(f"User '{args.username}' not found.", file=sys.stderr)
        return 1

    if args.cmd == "set-user":
        pw1 = getpass.getpass(f"Password for '{args.username}' (min 8 chars): ")
        pw2 = getpass.getpass("Confirm password: ")
        if pw1 != pw2:
            print("Passwords do not match.", file=sys.stderr)
            return 1
        try:
            auth.set_user(args.username, pw1)
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        print(f"Saved credentials for '{args.username}' in {auth.users_path}.")
        return 0

    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args_list = list(sys.argv[1:] if argv is None else argv)

    if args_list and args_list[0] == "auth":
        return _run_auth_cli(args_list[1:])

    if args_list and args_list[0] == "serve":
        args_list = args_list[1:]

    parser = argparse.ArgumentParser(
        description="Run the SENTINEL system monitoring web interface (or use 'auth' to manage users)."
    )
    parser.add_argument(
        "--host",
        default=os.environ.get("SENTINEL_HOST", "0.0.0.0"),
        help="Bind address (default: 0.0.0.0)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("SENTINEL_PORT", "8080")),
        help="Port (default: 8080)",
    )
    parser.add_argument(
        "--data-dir",
        default=None,
        help="Runtime data directory (default: $SENTINEL_DATA_DIR or ./data)",
    )
    args = parser.parse_args(args_list)

    try:
        asyncio.run(_serve(args.host, args.port, data_dir=args.data_dir))
    except KeyboardInterrupt:
        pass
    return 0
