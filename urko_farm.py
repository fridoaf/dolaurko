#!/usr/bin/env python3
"""URKO Telegram Mini App automation.

Safe defaults: tap with server-authoritative energy, claim the free dust bonus,
claim the matching dust task, spin only explicit free spins, and reinvest Gold
into permanent boosters. This script contains no raffle/deposit/swap/withdrawal calls.
"""
from __future__ import annotations

import argparse
import getpass
import math
import fcntl
import json
import os
import random
import signal
import sys
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any

import requests
import socketio

API = "https://api.urko.io"
API_V1 = API + "/v1"
ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
STOP = threading.Event()
BOOSTER_PRIORITY = ("recharging", "energy", "multiclick")


def seconds_until_energy_full(state: dict[str, Any]) -> int | None:
    """Return server-derived seconds until full, or None if rate is unknown."""
    energy = float(state.get("energyLeft") or 0)
    maximum = float(state.get("dailyEnergy") or 0)
    recharge = float(state.get("rechargingEnergyPerSecond") or 0)
    if maximum <= 0 or energy >= maximum:
        return 0
    if recharge <= 0:
        return None
    return max(0, math.ceil((maximum - energy) / recharge))


def choose_booster_upgrade(
    boosters: list[dict[str, Any]], gold: float,
) -> dict[str, Any] | None:
    """Choose the highest-priority booster that is currently affordable.

    An unaffordable higher-priority booster never blocks a lower-priority one.
    Maxed boosters use updateCost=-1 and are excluded.
    """
    by_id = {
        str(boost.get("id")): boost
        for boost in boosters
        if isinstance(boost, dict)
    }
    for booster_id in BOOSTER_PRIORITY:
        boost = by_id.get(booster_id)
        if not boost or boost.get("updateCostCurrency", "gold") != "gold":
            continue
        raw_cost = boost.get("updateCost")
        if raw_cost is None:
            continue
        try:
            cost = float(raw_cost)
        except (TypeError, ValueError):
            continue
        if cost >= 0 and cost <= float(gold):
            return boost
    return None


def log(message: str) -> None:
    print(time.strftime("[%Y-%m-%d %H:%M:%S]"), message, flush=True)


def parse_init_data(value: str) -> str:
    value = value.strip()
    if not value:
        raise ValueError("init-data kosong")
    if "tgWebAppData=" in value:
        fragment = urllib.parse.urlparse(value).fragment
        params = urllib.parse.parse_qs(fragment, keep_blank_values=True)
        values = params.get("tgWebAppData")
        if not values:
            raise ValueError("tgWebAppData tidak ditemukan di URL")
        value = values[0]
    # Raw initData must include a signed hash. Never log the value.
    parsed = urllib.parse.parse_qs(value, keep_blank_values=True)
    if not parsed.get("hash") or not parsed.get("user"):
        raise ValueError("init-data tidak valid: user/hash tidak ditemukan")
    return value


def parse_user_id(init_data: str) -> int:
    values = urllib.parse.parse_qs(init_data, keep_blank_values=True)
    user_raw = values.get("user", [""])[0]
    try:
        return int(json.loads(user_raw)["id"])
    except Exception as exc:
        raise ValueError("user id tidak dapat dibaca dari init-data") from exc


def validate_game_auth_context(init_data: str) -> None:
    """Reject Telegram launch contexts that URKO does not initialize."""
    values = urllib.parse.parse_qs(init_data, keep_blank_values=True)
    chat_type = values.get("chat_type", [""])[0]
    if chat_type in {"group", "supergroup", "channel"} and not values.get("query_id"):
        raise ValueError(
            "URL berasal dari Telegram group/supergroup dan URKO tidak mengirim state game. "
            "Buka URKO dari DM bot/tombol Mini App pribadi, lalu salin URL baru yang memiliki query_id."
        )


def safe_account(name: str) -> str:
    if not name or any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-" for c in name):
        raise ValueError("nama account hanya boleh huruf, angka, _ dan -")
    return name


def cred_file(account: str) -> Path:
    return DATA_DIR / safe_account(account)


def save_credential(account: str, init_data: str) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(DATA_DIR, 0o700)
    path = cred_file(account)
    temp = path.with_suffix(".tmp")
    temp.write_text(init_data, encoding="utf-8")
    os.chmod(temp, 0o600)
    os.replace(temp, path)
    os.chmod(path, 0o600)


def mint_config_path(account: str) -> Path:
    return DATA_DIR / f".mint.{safe_account(account)}.json"


def save_mint_config(account: str, config: dict[str, Any]) -> None:
    """Persist the Telegram session the bot uses to auto-mint a fresh initData."""
    DATA_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(DATA_DIR, 0o700)
    path = mint_config_path(account)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(config), encoding="utf-8")
    os.chmod(temp, 0o600)
    os.replace(temp, path)
    os.chmod(path, 0o600)


def load_mint_config(account: str) -> dict[str, Any] | None:
    """Return the saved mint config for `account`, or None if absent/invalid."""
    path = mint_config_path(account)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict) or not data.get("session") or not data.get("bot"):
        return None
    return data


def load_credential(args: argparse.Namespace) -> str:
    hidden = getpass.getpass("Paste URL Mini App dari DM bot (input disembunyikan): ") if args.import_auth else None
    supplied = hidden or args.init_data or os.getenv("URKO_INIT_DATA") or args.tap_url or os.getenv("URKO_TAP_URL")
    path = cred_file(args.account)
    if supplied:
        init_data = parse_init_data(supplied)
        validate_game_auth_context(init_data)
        if args.import_auth or args.save_auth or not path.exists():
            save_credential(args.account, init_data)
            log(f"Auth tersimpan aman untuk account '{args.account}'")
        return init_data
    if path.exists():
        init_data = parse_init_data(path.read_text(encoding="utf-8"))
        validate_game_auth_context(init_data)
        return init_data
    raise SystemExit("Auth tidak ditemukan. Pakai --tap-url URL atau --init-data DATA --save-auth")


def acquire_lock(account: str):
    DATA_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock_path = DATA_DIR / f".{safe_account(account)}.lock"
    # Do not truncate an active process' PID before obtaining the file lock.
    handle = lock_path.open("a+")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as exc:
        handle.close()
        raise SystemExit(f"Account '{account}' sudah dijalankan proses lain") from exc
    handle.seek(0)
    handle.truncate()
    handle.write(str(os.getpid()))
    handle.flush()
    os.fsync(handle.fileno())
    return handle


def stop_account(account: str) -> int:
    """Stop a background farmer using its account-specific PID lock file."""
    lock_path = DATA_DIR / f".{safe_account(account)}.lock"
    if not lock_path.exists():
        log(f"Tidak ada proses aktif untuk account '{account}'")
        return 0
    try:
        pid = int(lock_path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        lock_path.unlink(missing_ok=True)
        log(f"Lock account '{account}' rusak/stale; sudah dibersihkan")
        return 0

    proc = Path(f"/proc/{pid}")

    def process_running() -> bool:
        if not proc.exists():
            return False
        try:
            # A zombie has exited; it only remains until its parent calls wait().
            return (proc / "stat").read_text(encoding="utf-8").split()[2] != "Z"
        except (OSError, IndexError):
            return proc.exists()

    if not process_running():
        lock_path.unlink(missing_ok=True)
        log(f"Proses account '{account}' sudah mati; lock stale dibersihkan")
        return 0
    try:
        cmdline = (proc / "cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
    except OSError:
        cmdline = ""
    if "urko_farm.py" not in cmdline:
        raise SystemExit(f"PID {pid} bukan URKO farmer; tidak disentuh")

    log(f"Menghentikan URKO account '{account}' (PID {pid})...")
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        lock_path.unlink(missing_ok=True)
        return 0
    for _ in range(50):
        if not process_running():
            lock_path.unlink(missing_ok=True)
            log("URKO berhenti")
            return 0
        time.sleep(0.1)
    log("Belum berhenti setelah 5 detik; kirim SIGKILL")
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    for _ in range(20):
        if not process_running():
            break
        time.sleep(0.1)
    lock_path.unlink(missing_ok=True)
    if process_running():
        raise SystemExit(f"PID {pid} belum hilang; cek dengan: ps -p {pid} -o pid,state,cmd")
    log("URKO berhenti paksa")
    return 0


class UrkoClient:
    def __init__(self, init_data: str, account: str, dry_run: bool = False):
        self.init_data = init_data
        self.user_id = parse_user_id(init_data)
        self.account = account
        self.dry_run = dry_run
        self._auth_refresh_at = 0.0
        self.http = requests.Session()
        self.http.headers.update({
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Origin": "https://tap.urko.io",
            "Referer": "https://tap.urko.io/",
            "User-Agent": "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 Chrome/131 Mobile Safari/537.36",
            "launch-params": init_data,
        })
        self.sio = socketio.Client(
            reconnection=True,
            reconnection_attempts=8,
            reconnection_delay=2,
            reconnection_delay_max=30,
            logger=False,
            engineio_logger=False,
            request_timeout=20,
        )
        self.state: dict[str, Any] = {}
        self.state_at = 0.0
        self.state_event = threading.Event()
        self.connected_event = threading.Event()
        self._register_events()

    def _register_events(self) -> None:
        @self.sio.event
        def connect() -> None:
            self.connected_event.set()
            log("Socket terhubung")

        @self.sio.event
        def disconnect(reason=None) -> None:
            self.connected_event.clear()
            log(f"Socket terputus{': ' + str(reason) if reason else ''}")

        @self.sio.event
        def connect_error(data) -> None:
            self.connected_event.clear()
            log(f"Socket gagal: {self._safe_error(data)}")

        @self.sio.on("disconnect-many-connections")
        def many_connections(data=None) -> None:
            log("Server menolak banyak koneksi untuk akun ini")
            STOP.set()

        @self.sio.on("UPDATE_SCORE")
        def update_score(data) -> None:
            if isinstance(data, dict):
                self.state.update(data)
                self.state_at = time.time()
                self.state_event.set()

        @self.sio.on("UPDATE_LEVEL")
        def update_level(data) -> None:
            self.state["level"] = data
            self.state_at = time.time()
            self.state_event.set()

    @staticmethod
    def _safe_error(value: Any) -> str:
        text = str(value)
        # Never allow init data/query signatures to appear in logs.
        for marker in ("query_id=", "launchParams", "launch-params"):
            if marker in text:
                return "authentication/network error (detail disensor)"
        return text[:240]

    def post(self, path: str, body: dict[str, Any] | None = None, *, mutating: bool = False) -> Any:
        if self.dry_run and mutating:
            log(f"DRY-RUN skip POST {path}")
            return None
        for attempt in range(1, 5):
            try:
                response = self.http.post(API_V1 + path, json=body or {}, timeout=25)
                try:
                    data = response.json()
                except ValueError:
                    raise RuntimeError(f"HTTP {response.status_code}: non-JSON response")
                if response.status_code in (401, 403):
                    if self.refresh_expired_auth():
                        # Fresh initData minted + saved; re-issue this request with it.
                        continue
                    raise RuntimeError("auth ditolak/kedaluwarsa; buka ulang Mini App untuk URL baru")
                if response.status_code == 429:
                    delay = min(120, 5 * (2 ** (attempt - 1))) + random.uniform(0.2, 2.0)
                    log(f"REST rate limit; tunggu {delay:.1f}s")
                    STOP.wait(delay)
                    continue
                if response.status_code >= 400:
                    raise RuntimeError(f"HTTP {response.status_code}: {self._safe_error(data)}")
                if data.get("status") != "ok":
                    raise RuntimeError(self._safe_error(data.get("payload") or data))
                return data.get("payload")
            except (requests.RequestException, RuntimeError) as exc:
                if "auth ditolak" in str(exc) or attempt == 4:
                    raise
                delay = min(30, 2 ** attempt) + random.uniform(0.2, 1.2)
                log(f"REST retry {attempt}/4: {self._safe_error(exc)}; {delay:.1f}s")
                STOP.wait(delay)
        return None

    def refresh_expired_auth(self) -> bool:
        """Mint a fresh initData via a linked Telegram session and re-key this client.

        Returns True only when a new credential was obtained and saved. Throttled
        to one attempt per 60s so a transient mint failure cannot hammer telethon
        or the network. If no mint config is linked to this account, returns False
        so the caller falls back to the manual re-auth message.
        """
        now = time.time()
        if now - self._auth_refresh_at < 60:
            return False
        self._auth_refresh_at = now
        config = load_mint_config(self.account)
        if not config:
            return False
        try:
            import asyncio

            from get_initdata import mint_init_data

            raw = asyncio.run(mint_init_data(
                session=config["session"],
                bot=config["bot"],
                app=config.get("app"),
                start=config.get("start"),
            ))
        except Exception as exc:
            log(f"Auto-refresh auth gagal: {self._safe_error(exc)}")
            return False
        try:
            init_data = parse_init_data(raw)
            validate_game_auth_context(init_data)
            user_id = parse_user_id(init_data)
        except ValueError as exc:
            log(f"Auto-refresh auth invalid: {exc}")
            return False
        save_credential(self.account, init_data)
        # Re-key this instance so any reconnect uses the new credential.
        self.init_data = init_data
        self.user_id = user_id
        self.http.headers["launch-params"] = init_data
        try:
            if self.sio.connected:
                self.sio.disconnect()
        except Exception:
            pass
        log(f"Auth kedaluwarsa; initData baru di-mint otomatis untuk '{self.account}'")
        return True

    def connect(self, timeout: float = 25) -> dict[str, Any]:
        if self.dry_run:
            self.state = {
                "gold": 0, "usdt": 0, "energyLeft": 100,
                "dailyEnergy": 1000, "goldPerClick": 1,
                "rechargingEnergyPerSecond": 1,
            }
            self.state_event.set()
            return self.state
        if self.sio.connected:
            return self.state
        self.state_event.clear()
        auth = {"launchParams": self.init_data, "userId": self.user_id, "version": "v1"}
        self.sio.connect(
            API,
            auth=auth,
            transports=["websocket"],
            wait=True,
            wait_timeout=timeout,
            headers={"Origin": "https://tap.urko.io", "User-Agent": self.http.headers["User-Agent"]},
        )
        if not self.state_event.wait(timeout):
            raise RuntimeError("UPDATE_SCORE awal tidak diterima")
        return self.state

    def reconnect_for_state(self) -> dict[str, Any]:
        if self.dry_run:
            return self.state
        try:
            if self.sio.connected:
                self.sio.disconnect()
        except Exception:
            pass
        STOP.wait(random.uniform(1.0, 2.5))
        return self.connect()

    def disconnect(self) -> None:
        try:
            if self.sio.connected:
                self.sio.disconnect()
        except Exception:
            pass
        self.http.close()

    def summary(self) -> str:
        s = self.state
        return (
            f"gold={int(float(s.get('gold') or 0)):,} | "
            f"urko={float(s.get('usdt') or 0):g} | "
            f"energy={int(float(s.get('energyLeft') or 0))}/{int(float(s.get('dailyEnergy') or 0))} | "
            f"gold/click={float(s.get('goldPerClick') or 0):g} | level={s.get('level', '?')}"
        )

    def claim_dust(self, claim_task: bool = True) -> int:
        status = self.post("/user/dust", {"estado": True}) or {}
        if not status.get("lista") or int(status.get("quedanHoy") or 0) <= 0:
            wait_s = int(status.get("esperaSeg") or 0)
            if wait_s:
                log(f"Dust belum ready; sekitar {wait_s // 60}m {wait_s % 60}s")
            return 0
        result = self.post("/user/dust", {}, mutating=True) or {}
        if not result.get("ok"):
            log(f"Dust tidak diklaim: {self._safe_error(result)}")
            return 0
        prize = int(result.get("premio") or 0)
        if result.get("gold") is not None:
            self.state["gold"] = result["gold"]
        log(f"Dust claimed: +{prize:,} GOLD")
        if claim_task:
            try:
                task_result = self.post("/tasks/check", {"id": 42}, mutating=True)
                log(f"Task dust #42: {task_result}")
            except Exception as exc:
                log(f"Task dust belum bisa diklaim: {self._safe_error(exc)}")
        return prize

    def spin_free(self) -> int:
        spins = 0
        while not STOP.is_set():
            current = self.post("/wheel/current", {}) or {}
            free = int(current.get("freeSpins") or 0)
            if not current.get("activa") or free <= 0:
                return spins
            result = self.post("/wheel/spin", {}, mutating=True) or {}
            spins += 1
            log(f"FREE spin #{spins}: prize={result.get('prize')} amount={result.get('amount', 0)}")
            STOP.wait(random.uniform(5.0, 8.0))
        return spins

    def upgrade_best_booster(self) -> dict[str, Any] | None:
        """Buy at most one affordable permanent booster using the fixed hierarchy."""
        if self.dry_run:
            log("DRY-RUN booster check skipped (no live booster prices)")
            return None
        boosters = self.post("/boosts/get", {}) or []
        if not isinstance(boosters, list):
            raise RuntimeError("Daftar booster dari server tidak valid")
        gold = float(self.state.get("gold") or 0)
        selected = choose_booster_upgrade(boosters, gold)
        if selected is None:
            available = []
            for booster_id in BOOSTER_PRIORITY:
                boost = next((item for item in boosters if item.get("id") == booster_id), None)
                if not boost:
                    continue
                raw_cost = boost.get("updateCost")
                try:
                    cost = float(raw_cost) if raw_cost is not None else -1
                except (TypeError, ValueError):
                    continue
                if cost >= 0:
                    available.append(f"{boost.get('name', booster_id)}={int(cost):,}")
            if available:
                log(f"Booster belum terjangkau | gold={int(gold):,} | " + " | ".join(available))
            return None

        booster_id = str(selected["id"])
        name = str(selected.get("name") or booster_id)
        old_level = int(float(selected.get("level") or 0))
        cost = int(float(selected["updateCost"]))
        result = self.post("/boosts/buy", {"boost": booster_id}, mutating=True) or {}
        if result.get("newGoldPerClick") is not None:
            self.state["goldPerClick"] = result["newGoldPerClick"]
        if result.get("dailyEnergy") is not None:
            self.state["dailyEnergy"] = result["dailyEnergy"]
        if result.get("rechargingEnergy") is not None:
            self.state["rechargingEnergyPerSecond"] = result["rechargingEnergy"]
        self.state["gold"] = (
            result["gold"] if result.get("gold") is not None else max(0, gold - cost)
        )
        purchased = {
            "id": booster_id,
            "name": name,
            "oldLevel": old_level,
            "newLevel": old_level + 1,
            "cost": cost,
        }
        log(
            f"BOOST UPGRADED | {name} Lv.{old_level}→{old_level + 1} | "
            f"cost={cost:,} Gold | {self.summary()}"
        )
        return purchased

    def send_taps(self, count: int) -> int:
        """Send one native-size batch and account for it locally.

        The official client emits CLICKS without an acknowledgement and updates
        its Redux state locally. UPDATE_SCORE is normally sent only on connect,
        so waiting for it after every batch causes false timeouts and ambiguous
        retries. Socket.IO's ordered delivery plus a final reconnect is the
        matching protocol: never retry an already emitted batch.
        """
        if count <= 0:
            return 0
        if self.dry_run:
            log(f"DRY-RUN CLICKS count={count}")
        else:
            if not self.sio.connected:
                self.connect()
            self.sio.emit("CLICKS", {"count": int(count)})
        energy = int(float(self.state.get("energyLeft") or 0))
        gold = float(self.state.get("gold") or 0)
        per_click = float(self.state.get("goldPerClick") or 1)
        # Official frontend both adds and subtracts goldPerClick per touch.
        self.state["energyLeft"] = max(0, energy - int(count * per_click))
        self.state["gold"] = gold + count * per_click
        return count

    def tap_energy(self, max_taps: int = 0, reserve: int = 0, speed_multiplier: float = 3.0) -> int:
        total = 0
        gold_before = float(self.state.get("gold") or 0)
        speed_multiplier = max(0.1, float(speed_multiplier))
        while not STOP.is_set():
            energy = int(float(self.state.get("energyLeft") or 0))
            energy_per_click = max(1, int(float(self.state.get("goldPerClick") or 1)))
            available = max(0, (energy - reserve) // energy_per_click)
            if max_taps > 0:
                available = min(available, max_taps - total)
            if available <= 0:
                break
            batch = min(available, random.randint(8, 20))
            # Simulate the time needed to physically produce this batch before flush.
            cps = min(7.2, max(3.2, random.gauss(5.1, 0.8)))
            delay = (batch / cps + random.uniform(0.15, 0.9)) / speed_multiplier
            if random.random() < 0.10:
                delay += random.uniform(1.2, 3.8) / speed_multiplier
            if total and total % random.randint(140, 230) < batch:
                delay += random.uniform(4.0, 11.0) / speed_multiplier
            if STOP.wait(delay):
                break
            accepted = self.send_taps(batch)
            total += accepted
            log(f"Tap +{accepted} (session {total}) | {self.summary()}")
        if total > 0 and not self.dry_run:
            # Let the final Socket.IO packet flush, then obtain authoritative state.
            STOP.wait(random.uniform(1.2, 2.2))
            self.reconnect_for_state()
            server_delta = float(self.state.get("gold") or 0) - gold_before
            log(f"Server verified | gold delta={server_delta:g} | {self.summary()}")
        return total

    def cooldown_until_energy_full(self, fallback_poll: int = 60, deadline: float = 0) -> bool:
        """Do not tap until authoritative server energy reaches its maximum."""
        fallback_poll = max(20, int(fallback_poll))
        while not STOP.is_set():
            energy = int(float(self.state.get("energyLeft") or 0))
            maximum = int(float(self.state.get("dailyEnergy") or 0))
            recharge = float(self.state.get("rechargingEnergyPerSecond") or 0)
            if maximum > 0 and energy >= maximum:
                log("ENERGY FULL | " + self.summary())
                return True

            eta = seconds_until_energy_full(self.state)
            eta_label = f"{eta}s" if eta is not None else "unknown"
            log(
                f"COOLDOWN | {self.summary()} | recharge={recharge:g}/s | "
                f"ETA full={eta_label}"
            )

            if self.dry_run:
                # A dry run must prove the state transition without sleeping.
                if maximum > 0:
                    self.state["energyLeft"] = maximum
                    return True
                return False

            sleep_for = float(eta if eta is not None else fallback_poll)
            # Small server-clock buffer, still interruptible by Ctrl+C.
            if eta is not None:
                sleep_for += 2.0
            if deadline:
                remaining = deadline - time.time()
                if remaining <= 0:
                    return False
                sleep_for = min(sleep_for, remaining)
            if STOP.wait(sleep_for):
                return False
            if deadline and time.time() >= deadline:
                return False
            try:
                self.reconnect_for_state()
                log("Cooldown check | " + self.summary())
            except Exception as exc:
                log(f"Cooldown reconnect gagal: {self._safe_error(exc)}")
                if "auth ditolak" in str(exc).lower():
                    return False
                if STOP.wait(fallback_poll):
                    return False
        return False


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="URKO safe farming automation")
    p.add_argument("--account", default="default")
    p.add_argument("--init-data", help="raw Telegram initData")
    p.add_argument("--tap-url", help="full Telegram WebApp URL")
    p.add_argument("--import-auth", action="store_true", help="paste URL via hidden prompt and save it")
    p.add_argument("--save-auth", action="store_true")
    p.add_argument("--clear-auth", action="store_true")
    p.add_argument("--stop", action="store_true", help="stop background farmer for --account")
    p.add_argument("--list-accounts", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--state-only", action="store_true")
    p.add_argument("--duration-minutes", type=float, default=0, help="0 = until Ctrl+C/auth expiry")
    p.add_argument("--max-taps", type=int, default=0, help="maximum taps for this process; 0 = unlimited")
    p.add_argument("--speed-multiplier", type=float, default=3.0, help="tap speed multiplier; default 3.0")
    p.add_argument("--reserve-energy", type=int, default=0)
    p.add_argument("--poll-seconds", type=int, default=60)
    p.add_argument("--no-dust", action="store_true")
    p.add_argument("--no-dust-task", action="store_true")
    p.add_argument("--no-free-wheel", action="store_true")
    p.add_argument(
        "--no-auto-upgrade",
        action="store_true",
        help="disable automatic permanent booster upgrades",
    )
    p.add_argument("--chess-games", type=int, default=0, help="new Stockfish Chess games before tap farming")
    p.add_argument("--chess-bet", type=int, default=3000)
    p.add_argument("--chess-reserve-gold", type=int, default=0)
    p.add_argument("--chess-think-seconds", type=float, default=1.0)
    return p


def main() -> int:
    args = build_parser().parse_args()
    if args.speed_multiplier <= 0:
        raise SystemExit("--speed-multiplier harus lebih dari 0")
    args.account = safe_account(args.account)
    DATA_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(DATA_DIR, 0o700)
    if args.stop:
        return stop_account(args.account)
    if args.list_accounts:
        for path in sorted(DATA_DIR.iterdir()):
            if path.is_file() and not path.name.startswith(".") and not path.name.startswith("state_"):
                print(path.name)
        return 0
    if args.clear_auth:
        path = cred_file(args.account)
        if path.exists():
            path.unlink()
            log(f"Auth account '{args.account}' dihapus")
        return 0

    init_data = load_credential(args)
    lock = acquire_lock(args.account)
    client = UrkoClient(init_data, args.account, args.dry_run)
    started = time.time()
    deadline = started + args.duration_minutes * 60 if args.duration_minutes > 0 else 0
    total_taps = 0

    def stop_handler(signum, frame):
        if not STOP.is_set():
            log("Stop signal diterima; menyelesaikan batch aktif...")
        STOP.set()

    signal.signal(signal.SIGINT, stop_handler)
    signal.signal(signal.SIGTERM, stop_handler)

    try:
        if args.chess_games > 0 and not args.dry_run and not args.state_only:
            from urko_chess import (
                UrkoChessRunner,
                UrkoGameClient,
                find_stockfish,
            )

            game_client = None
            chess_runner = None
            try:
                game_client = UrkoGameClient(init_data)
                chess_runner = UrkoChessRunner(
                    game_client,
                    find_stockfish(),
                    think_time=args.chess_think_seconds,
                )
                chess_runner.run(
                    games=args.chess_games,
                    bet=args.chess_bet,
                    reserve=max(0, args.chess_reserve_gold),
                    account=args.account,
                )
            finally:
                if chess_runner is not None:
                    chess_runner.close()
                if game_client is not None:
                    game_client.close()
        try:
            client.connect()
        except RuntimeError:
            if not client.refresh_expired_auth():
                raise
            client.connect()
        log("Initial state | " + client.summary())
        if args.state_only:
            return 0
        while not STOP.is_set():
            if deadline and time.time() >= deadline:
                break
            if not args.no_dust:
                try:
                    client.claim_dust(claim_task=not args.no_dust_task)
                except Exception as exc:
                    log(f"Dust error: {client._safe_error(exc)}")
            if not args.no_free_wheel:
                try:
                    client.spin_free()
                except Exception as exc:
                    log(f"Free wheel error: {client._safe_error(exc)}")
            remaining = 0 if args.max_taps <= 0 else max(0, args.max_taps - total_taps)
            if args.max_taps <= 0 or remaining > 0:
                try:
                    total_taps += client.tap_energy(
                        max_taps=remaining,
                        reserve=max(0, args.reserve_energy),
                        speed_multiplier=args.speed_multiplier,
                    )
                except Exception as exc:
                    log(f"Tap error: {client._safe_error(exc)}")
            if not args.no_auto_upgrade:
                try:
                    client.upgrade_best_booster()
                except Exception as exc:
                    log(f"Booster upgrade error: {client._safe_error(exc)}")
            if args.max_taps > 0 and total_taps >= args.max_taps:
                break
            if not client.cooldown_until_energy_full(
                fallback_poll=args.poll_seconds,
                deadline=deadline,
            ):
                break
        log(f"Selesai | taps={total_taps} | {client.summary()}")
        return 0
    finally:
        client.disconnect()
        lock.close()


def entrypoint() -> int:
    try:
        return main()
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(entrypoint())
