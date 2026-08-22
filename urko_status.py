#!/usr/bin/env python3
"""Read safe, browser-ready URKO account state without exposing credentials."""
from __future__ import annotations

import argparse
import json
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import urko_farm
from urko_farm import DATA_DIR, UrkoClient, parse_init_data, safe_account, validate_game_auth_context

# The status command must emit exactly one JSON document. Socket callbacks in
# UrkoClient use the module logger, so silence it for this dedicated process.
urko_farm.log = lambda _message: None

SAFE_FIELDS = {
    "gold": "gold",
    "urko": "usdt",
    "energy": "energyLeft",
    "maxEnergy": "dailyEnergy",
    "goldPerClick": "goldPerClick",
    "level": "level",
    "rechargePerSecond": "rechargingEnergyPerSecond",
}


def saved_accounts() -> list[str]:
    if not DATA_DIR.exists():
        return []
    return sorted(
        p.name
        for p in DATA_DIR.iterdir()
        if p.is_file()
        and not p.name.startswith(".")
        and not p.name.startswith("state_")
        and p.name != "README.md"
    )


def safe_number(value: Any, *, integer: bool = False) -> int | float:
    try:
        number = float(value or 0)
    except (TypeError, ValueError):
        return 0
    return int(number) if integer else number


def public_state(account: str, state: dict[str, Any], elapsed_ms: int) -> dict[str, Any]:
    result: dict[str, Any] = {
        "name": account,
        "status": "idle",
        "updatedAt": int(time.time() * 1000),
        "latencyMs": elapsed_ms,
    }
    for public, source in SAFE_FIELDS.items():
        value = state.get(source)
        if public == "level":
            result[public] = str(value or "?")
        elif public in {"gold", "energy", "maxEnergy"}:
            result[public] = safe_number(value, integer=True)
        else:
            result[public] = safe_number(value)
    return result


def read_account(account: str, timeout: float = 20.0) -> dict[str, Any]:
    started = time.monotonic()
    account = safe_account(account)
    path = DATA_DIR / account
    if not path.is_file():
        return {"name": account, "status": "missing", "error": "Auth akun tidak ditemukan."}
    client: UrkoClient | None = None
    try:
        init_data = parse_init_data(path.read_text(encoding="utf-8"))
        validate_game_auth_context(init_data)
        client = UrkoClient(init_data, account)
        state = client.connect(timeout=timeout)
        return public_state(account, state, round((time.monotonic() - started) * 1000))
    except Exception as exc:
        message = UrkoClient._safe_error(exc)
        return {
            "name": account,
            "status": "error",
            "error": message,
            "updatedAt": int(time.time() * 1000),
            "latencyMs": round((time.monotonic() - started) * 1000),
        }
    finally:
        if client is not None:
            client.disconnect()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Read safe URKO account state as JSON")
    parser.add_argument("--accounts", help="comma-separated; default = all saved accounts")
    parser.add_argument("--timeout", type=float, default=20.0)
    parser.add_argument("--workers", type=int, default=3)
    return parser


def main() -> int:
    args = build_parser().parse_args()
    accounts = (
        [safe_account(item.strip()) for item in args.accounts.split(",") if item.strip()]
        if args.accounts
        else saved_accounts()
    )
    if not accounts:
        print(json.dumps({"accounts": []}, separators=(",", ":")))
        return 0
    workers = max(1, min(args.workers, len(accounts), 5))
    results: dict[str, dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(read_account, name, max(3.0, args.timeout)): name for name in accounts}
        for future in as_completed(futures):
            name = futures[future]
            try:
                results[name] = future.result()
            except Exception as exc:  # pragma: no cover - defensive worker boundary
                results[name] = {"name": name, "status": "error", "error": UrkoClient._safe_error(exc)}
    print(json.dumps({"accounts": [results[name] for name in accounts]}, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
