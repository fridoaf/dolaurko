#!/usr/bin/env python3
"""Parallel supervisor for URKO farmer accounts."""
from __future__ import annotations

import argparse
import math
import os
import re
import selectors
import signal
import subprocess
import sys
import time
from pathlib import Path
from dataclasses import dataclass, field
from typing import TextIO, cast

from rich.align import Align
from rich.columns import Columns
from rich.console import Console, Group
from rich.live import Live
from rich.panel import Panel
from rich.progress_bar import ProgressBar
from rich.table import Table
from rich.text import Text

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
PYTHON = ROOT / ".venv" / "bin" / "python"
FARMER = ROOT / "urko_farm.py"
STOP = False

STATE_RE = re.compile(
    r"gold=(?P<gold>[\d,]+).*?urko=(?P<urko>[\d.]+).*?"
    r"energy=(?P<energy>\d+)/(?P<max_energy>\d+).*?"
    r"gold/click=(?P<gold_per_click>[\d.]+).*?level=(?P<level>\S+)"
)
TAP_RE = re.compile(r"Tap \+(?P<batch>\d+) \(session (?P<session>\d+)\)")
COOLDOWN_RE = re.compile(r"ETA full=(?P<seconds>\d+)s")


@dataclass
class AccountStats:
    name: str
    started_at: float = field(default_factory=time.time)
    status: str = "STARTING"
    gold: float = 0
    start_gold: float | None = None
    urko: float = 0
    energy: int = 0
    max_energy: int = 0
    gold_per_click: float = 0
    level: str = "?"
    session_taps: int = 0
    first_tap_at: float | None = None
    last_update: float = 0
    last_event: str = "Menunggu koneksi..."
    cooldown_eta_seconds: int | None = None

    def ingest(self, line: str, now: float | None = None) -> None:
        now = time.time() if now is None else now
        clean = line.strip()
        self.last_event = re.sub(r"^\[[^]]+\]\s*", "", clean)[:160]
        self.last_update = now
        state = STATE_RE.search(clean)
        if state:
            new_gold = float(state.group("gold").replace(",", ""))
            if self.start_gold is None:
                self.start_gold = new_gold
            self.gold = new_gold
            self.urko = float(state.group("urko"))
            self.energy = int(state.group("energy"))
            self.max_energy = int(state.group("max_energy"))
            self.gold_per_click = float(state.group("gold_per_click"))
            self.level = state.group("level")
        tap = TAP_RE.search(clean)
        if tap:
            self.session_taps = int(tap.group("session"))
            self.first_tap_at = self.first_tap_at or self.started_at
            self.status = "TAPPING"
            self.cooldown_eta_seconds = None
        elif "COOLDOWN" in clean:
            self.status = "COOLDOWN"
            cooldown = COOLDOWN_RE.search(clean)
            self.cooldown_eta_seconds = int(cooldown.group("seconds")) if cooldown else None
        elif "ENERGY FULL" in clean:
            self.status = "READY"
            self.cooldown_eta_seconds = 0
        elif "Initial state" in clean or "Refreshed" in clean or "Socket terhubung" in clean:
            self.status = "READY"
        elif "Menunggu regenerasi" in clean:
            self.status = "WAITING"
        elif "Selesai" in clean:
            self.status = "DONE"
        elif "error" in clean.lower() or "gagal" in clean.lower() or "ditolak" in clean.lower():
            self.status = "ERROR"
        elif "Stop signal" in clean or "Socket terputus" in clean:
            self.status = "STOPPING"

    @property
    def gold_gain(self) -> float:
        return max(0, self.gold - (self.start_gold if self.start_gold is not None else self.gold))

    @property
    def elapsed_hours(self) -> float:
        if not self.last_update:
            return 0
        return max((self.last_update - self.started_at) / 3600, 0)

    @property
    def gold_per_hour(self) -> float:
        # Estimate tap production only. Balance delta may include dust/task/wheel
        # bonuses and would make the hourly projection wildly misleading.
        tap_gold = self.session_taps * self.gold_per_click
        return tap_gold / self.elapsed_hours if self.elapsed_hours > 0 else 0

    @property
    def urko_equivalent_per_hour(self) -> float:
        return self.gold_per_hour / 500

    @property
    def taps_per_minute(self) -> float:
        elapsed_min = self.elapsed_hours * 60
        return self.session_taps / elapsed_min if elapsed_min > 0 else 0

    @property
    def energy_eta_minutes(self) -> float | None:
        energy_per_min = self.taps_per_minute * max(1, self.gold_per_click)
        return self.energy / energy_per_min if energy_per_min > 0 else None

    @property
    def eta_text(self) -> str:
        if self.status == "COOLDOWN":
            if self.cooldown_eta_seconds is None:
                return "full ?"
            minutes = math.ceil(self.cooldown_eta_seconds / 60)
            return f"full {minutes}m"
        eta = self.energy_eta_minutes
        if eta is None:
            return "—"
        return f"{eta:.0f}m" if eta < 60 else f"{eta / 60:.1f}h"


def compact_number(value: float) -> str:
    if abs(value) >= 1_000_000:
        return f"{value / 1_000_000:.2f}M"
    if abs(value) >= 1_000:
        return f"{value / 1_000:.1f}K"
    return f"{value:.0f}"


def status_text(status: str) -> Text:
    colors = {
        "STARTING": "yellow", "READY": "cyan", "TAPPING": "bold green",
        "WAITING": "blue", "COOLDOWN": "bold blue", "DONE": "green",
        "STOPPING": "yellow", "ERROR": "bold red",
    }
    return Text(status, style=colors.get(status, "white"))


def build_dashboard(states: dict[str, AccountStats], events: list[str], speed_multiplier: float):
    header = Table.grid(expand=True)
    header.add_column(ratio=1)
    header.add_column(justify="right")
    header.add_row(
        Text("URKO // MULTI FARM", style="bold bright_cyan"),
        Text(f"LIVE  •  SPEED {speed_multiplier:g}×", style="bold bright_green"),
    )

    account_panels = []
    total_gain = total_rate = total_urko_rate = 0.0
    for name, stats in states.items():
        total_gain += stats.gold_gain
        total_rate += stats.gold_per_hour
        total_urko_rate += stats.urko_equivalent_per_hour
        ratio = stats.energy / stats.max_energy if stats.max_energy else 0
        eta_text = stats.eta_text

        identity = Table.grid(expand=True)
        identity.add_column(ratio=1)
        identity.add_column(justify="right")
        identity.add_row(
            Text.assemble((name, "bold white"), "  ", status_text(stats.status), (f"  {stats.level}", "magenta")),
            Text(f"Gold {stats.gold:,.0f}   Δ +{stats.gold_gain:,.0f}   URKO {stats.urko:g}", style="bright_yellow"),
        )
        energy_row = Table.grid(expand=True)
        energy_row.add_column(width=8)
        energy_row.add_column(ratio=1)
        energy_row.add_column(width=23, justify="right")
        energy_row.add_row(
            Text("ENERGY", style="bright_black"),
            ProgressBar(
                total=1, completed=max(0, min(1, ratio)), width=None,
                style="grey23", complete_style="bright_green" if ratio > .2 else "bright_red",
            ),
            Text(f"{stats.energy:,}/{stats.max_energy:,} · ETA {eta_text}", style="bright_black"),
        )
        metrics = Table.grid(expand=True)
        for _ in range(4):
            metrics.add_column(ratio=1)
        metrics.add_row(
            Text(f"Taps  {stats.session_taps:,}", style="white"),
            Text(f"Tap/mnt  {stats.taps_per_minute:.0f}", style="bright_green"),
            Text(f"Gold/jam  {compact_number(stats.gold_per_hour)}", style="cyan"),
            Text(f"URKO/jam  {stats.urko_equivalent_per_hour:.2f}", style="bright_cyan"),
        )
        account_panels.append(
            Panel(Group(identity, energy_row, metrics), border_style="green" if stats.status == "TAPPING" else "grey35")
        )
    accounts_view = Group(*account_panels)

    cards = Columns([
        Panel(Text(f"+{total_gain:,.0f}", style="bold bright_green"), title="TOTAL Δ GOLD", border_style="green"),
        Panel(Text(f"{compact_number(total_rate)}", style="bold cyan"), title="EST. GOLD/JAM", border_style="cyan"),
        Panel(Text(f"{total_urko_rate:.2f}", style="bold bright_yellow"), title="EST. URKO/JAM", border_style="yellow"),
    ], equal=True, expand=True)
    event_text = Text("\n".join(events[-4:]) if events else "Belum ada event", style="bright_black")
    footer = Align.center(Text("Ctrl+C  stop semua  •  500 Gold = 1 URKO  •  estimasi berdasarkan laju sesi", style="dim"))
    return Panel(Group(header, cards, accounts_view, Panel(event_text, title="LAST EVENTS", border_style="grey35"), footer), border_style="bright_cyan", title="URKO FARM CONTROL DECK")


def log(message: str) -> None:
    print(time.strftime("[%Y-%m-%d %H:%M:%S]"), f"[supervisor] {message}", flush=True)


def valid_account(name: str) -> bool:
    return bool(name) and all(c.isalnum() or c in "_-" for c in name)


def stored_accounts() -> list[str]:
    if not DATA_DIR.exists():
        return []
    result = []
    for path in sorted(DATA_DIR.iterdir()):
        if not path.is_file() or path.name.startswith(".") or path.name.startswith("state_"):
            continue
        if valid_account(path.name):
            result.append(path.name)
    return result


def selected_accounts(value: str | None) -> list[str]:
    available = stored_accounts()
    if not value:
        return available
    requested = []
    for raw in value.split(","):
        name = raw.strip()
        if not valid_account(name):
            raise SystemExit(f"Nama account tidak valid: {name!r}")
        if name not in requested:
            requested.append(name)
    missing = [name for name in requested if name not in available]
    if missing:
        raise SystemExit("Credential account tidak ditemukan: " + ", ".join(missing))
    return requested


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Run multiple URKO accounts in parallel")
    p.add_argument("--accounts", help="comma-separated; default = all saved accounts")
    p.add_argument("--stop-all", action="store_true", help="stop selected/all saved accounts")
    p.add_argument("--plain", action="store_true", help="disable live dashboard and print ordinary logs")
    p.add_argument("--dashboard", action="store_true", help="force live dashboard even when TTY detection is unavailable")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--state-only", action="store_true")
    p.add_argument("--duration-minutes", type=float, default=0)
    p.add_argument("--max-taps", type=int, default=0, help="per account")
    p.add_argument("--speed-multiplier", type=float, default=3.0, help="per-account tap speed; default 3.0")
    p.add_argument("--reserve-energy", type=int, default=0)
    p.add_argument("--poll-seconds", type=int, default=60)
    p.add_argument("--no-dust", action="store_true")
    p.add_argument("--no-dust-task", action="store_true")
    p.add_argument("--no-free-wheel", action="store_true")
    p.add_argument("--no-auto-upgrade", action="store_true")
    p.add_argument("--chess-games", type=int, default=0, help="new Stockfish Chess games per account before tapping")
    p.add_argument("--chess-bet", type=int, default=3000)
    p.add_argument("--chess-reserve-gold", type=int, default=0)
    p.add_argument("--chess-think-seconds", type=float, default=1.0)
    return p


def child_command(account: str, args: argparse.Namespace) -> list[str]:
    cmd = [str(PYTHON), "-u", str(FARMER), "--account", account]
    if args.dry_run:
        cmd.append("--dry-run")
    if args.state_only:
        cmd.append("--state-only")
    if args.duration_minutes > 0:
        cmd += ["--duration-minutes", str(args.duration_minutes)]
    if args.max_taps > 0:
        cmd += ["--max-taps", str(args.max_taps)]
    cmd += ["--speed-multiplier", str(args.speed_multiplier)]
    if args.reserve_energy > 0:
        cmd += ["--reserve-energy", str(args.reserve_energy)]
    cmd += ["--poll-seconds", str(args.poll_seconds)]
    if args.no_dust:
        cmd.append("--no-dust")
    if args.no_dust_task:
        cmd.append("--no-dust-task")
    if args.no_free_wheel:
        cmd.append("--no-free-wheel")
    if args.no_auto_upgrade:
        cmd.append("--no-auto-upgrade")
    if args.chess_games > 0:
        cmd += [
            "--chess-games", str(args.chess_games),
            "--chess-bet", str(args.chess_bet),
            "--chess-reserve-gold", str(args.chess_reserve_gold),
            "--chess-think-seconds", str(args.chess_think_seconds),
        ]
    return cmd


def terminate_children(children: dict[str, subprocess.Popen[str]]) -> None:
    live = {name: proc for name, proc in children.items() if proc.poll() is None}
    if not live:
        return
    log("Menghentikan semua child: " + ", ".join(live))
    for proc in live.values():
        try:
            proc.send_signal(signal.SIGTERM)
        except ProcessLookupError:
            pass
    deadline = time.time() + 7
    while time.time() < deadline and any(proc.poll() is None for proc in live.values()):
        time.sleep(0.1)
    for name, proc in live.items():
        if proc.poll() is None:
            log(f"{name} belum berhenti; SIGKILL")
            try:
                proc.kill()
            except ProcessLookupError:
                pass


def main() -> int:
    global STOP
    args = parser().parse_args()
    accounts = selected_accounts(args.accounts)
    if not accounts:
        raise SystemExit("Tidak ada credential akun di data/")
    if args.stop_all:
        worst = 0
        for account in accounts:
            result = subprocess.run(
                [str(PYTHON), str(FARMER), "--stop", "--account", account],
                cwd=ROOT,
            )
            worst = max(worst, result.returncode)
        return worst

    dashboard_enabled = (sys.stdout.isatty() or args.dashboard) and not args.plain
    console = Console()
    states = {account: AccountStats(account) for account in accounts}
    events = [f"{time.strftime('%H:%M:%S')}  supervisor · starting {', '.join(accounts)}"]
    live: Live | None = None
    children: dict[str, subprocess.Popen[str]] = {}
    exit_codes: list[int] = []
    selector = selectors.DefaultSelector()

    def on_signal(signum, frame) -> None:
        global STOP
        if not STOP:
            STOP = True
            log("Ctrl+C/stop diterima")

    signal.signal(signal.SIGINT, on_signal)
    signal.signal(signal.SIGTERM, on_signal)

    if not dashboard_enabled:
        log("Menjalankan paralel: " + ", ".join(accounts))
    try:
        for account in accounts:
            proc = subprocess.Popen(
                child_command(account, args),
                cwd=ROOT,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                start_new_session=False,
                env={**os.environ, "PYTHONUNBUFFERED": "1"},
            )
            children[account] = proc
            assert proc.stdout is not None
            selector.register(proc.stdout, selectors.EVENT_READ, account)

        if dashboard_enabled:
            live_session = Live(
                build_dashboard(states, events, args.speed_multiplier),
                console=console,
                refresh_per_second=4,
                transient=False,
                vertical_overflow="crop",
            )
            live_session.start(refresh=True)
            live = live_session

        while children and not STOP:
            for key, _ in selector.select(timeout=0.25):
                account = key.data
                stream = cast(TextIO, key.fileobj)
                line = stream.readline()
                if line:
                    states[account].ingest(line)
                    event = f"{time.strftime('%H:%M:%S')}  {account} · {states[account].last_event}"
                    events.append(event)
                    if len(events) > 100:
                        del events[:-100]
                    if live is not None:
                        live.update(build_dashboard(states, events, args.speed_multiplier), refresh=True)
                    else:
                        print(f"[{account}] {line}", end="", flush=True)
                else:
                    try:
                        selector.unregister(stream)
                    except Exception:
                        pass
            for account, proc in list(children.items()):
                if proc.poll() is None:
                    continue
                if proc.stdout is not None:
                    for line in proc.stdout:
                        states[account].ingest(line)
                        events.append(f"{time.strftime('%H:%M:%S')}  {account} · {states[account].last_event}")
                        if live is None:
                            print(f"[{account}] {line}", end="", flush=True)
                code = proc.returncode or 0
                exit_codes.append(code)
                states[account].status = "DONE" if code == 0 else "ERROR"
                events.append(f"{time.strftime('%H:%M:%S')}  {account} · selesai exit={code}")
                if live is not None:
                    live.update(build_dashboard(states, events, args.speed_multiplier), refresh=True)
                else:
                    log(f"{account} selesai exit={code}")
                del children[account]
        return 130 if STOP else max(exit_codes, default=0)
    finally:
        if STOP:
            events.append(f"{time.strftime('%H:%M:%S')}  supervisor · menghentikan semua akun")
            if live is not None:
                live.update(build_dashboard(states, events, args.speed_multiplier), refresh=True)
        terminate_children(children)
        for account, proc in children.items():
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
            states[account].status = "DONE" if proc.returncode == 0 else "ERROR"
            if live is None:
                log(f"{account} stopped exit={proc.returncode}")
        if live is not None:
            live.update(build_dashboard(states, events, args.speed_multiplier), refresh=True)
            live.stop()
        selector.close()


if __name__ == "__main__":
    raise SystemExit(main())
