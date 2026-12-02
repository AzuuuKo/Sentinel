#!/usr/bin/env python3
"""CLI utility to manage SENTINEL login accounts."""

from __future__ import annotations

import argparse
import getpass
import os
import sys

from sentinel.auth import AuthManager


def main() -> int:
    root = os.path.dirname(os.path.abspath(__file__))
    auth = AuthManager(root)

    parser = argparse.ArgumentParser(description="Manage SENTINEL web login users.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_set = sub.add_parser("set-user", help="Create or update a user password")
    p_set.add_argument("username", help="Username to create or update")

    p_del = sub.add_parser("delete", help="Delete a user")
    p_del.add_argument("username", help="Username to remove")

    sub.add_parser("list", help="List configured usernames")

    args = parser.parse_args()

    if args.cmd == "list":
        users = auth.list_users()
        if not users:
            print("No users configured yet (web first-time setup is enabled).")
        else:
            for u in users:
                print(u)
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


if __name__ == "__main__":
    sys.exit(main())
