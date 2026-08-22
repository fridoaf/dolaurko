#!/usr/bin/env python3
"""Credential management adapter for the localhost control server.

Credential material is accepted via stdin only so it never appears in argv or
process listings. Output is always safe JSON and never echoes the material.
"""
from __future__ import annotations

import argparse
import json
import sys

from urko_farm import cred_file, parse_init_data, safe_account, save_credential, validate_game_auth_context

MAX_STDIN_BYTES = 64 * 1024


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Manage URKO auth via stdin")
    parser.add_argument("action", choices=("save", "clear"))
    parser.add_argument("--account", required=True)
    return parser


def read_secret() -> str:
    value = sys.stdin.read(MAX_STDIN_BYTES + 1)
    if len(value.encode("utf-8")) > MAX_STDIN_BYTES:
        raise ValueError("URL auth terlalu panjang.")
    if not value.strip():
        raise ValueError("URL Mini App wajib diisi.")
    return value.strip()


def main() -> int:
    args = build_parser().parse_args()
    account = safe_account(args.account)
    path = cred_file(account)
    if args.action == "clear":
        existed = path.exists()
        path.unlink(missing_ok=True)
        print(json.dumps({"ok": True, "account": account, "removed": existed}, separators=(",", ":")))
        return 0

    init_data = parse_init_data(read_secret())
    validate_game_auth_context(init_data)
    save_credential(account, init_data)
    print(json.dumps({"ok": True, "account": account}, separators=(",", ":")))
    return 0


def entrypoint() -> int:
    try:
        return main()
    except (ValueError, OSError) as exc:
        # Existing validators do not include credential values in their errors.
        print(json.dumps({"ok": False, "error": str(exc)[:240]}, separators=(",", ":")))
        return 2


if __name__ == "__main__":
    raise SystemExit(entrypoint())
