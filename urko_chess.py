#!/usr/bin/env python3
"""Automated URKO Chess player using a local UCI engine (Stockfish).

The server remains authoritative: only moves listed in the live ``legales``
payload are submitted.  New wagers are opt-in and guarded by a Gold reserve.
Existing live Chess games are resumed before a new table is opened.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import random
import signal
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO, Callable

import chess
import chess.engine
import requests

from urko_farm import DATA_DIR, STOP, cred_file, log, parse_init_data, safe_account

API_FACES = ("https://api.urko.io", "https://api1.urko.io", "https://api2.urko.io")
DEFAULT_ENGINE_PATHS = (
    str(Path.home() / ".local/bin/stockfish18"),
    "/usr/games/stockfish",
    "/usr/bin/stockfish",
    "stockfish",
)
MIN_CHESS_BET = 3_000
CHESS_LOCK_PATH = DATA_DIR / ".chess.queue.lock"
# Anti-draw: engine time per position (seconds) for normal vs repetition search.
REP_FAST_SECONDS = 1.0
REP_DEEP_SECONDS = 6.0
# Anti-draw: how much worse (centipawns, engine POV) an alternative move may be.
REP_CP_TOLERANCE = 60
# Anti-draw economics: a draw banks 0 Gold while a loss costs the full bet, so
# escaping a repetition/draw into a still-playable position is worth paying far
# more than REP_CP_TOLERANCE — the draw wins nothing, playing on keeps real
# winning chances. Only applied when the position is NOT already lost, and only
# toward alternatives that stay playable (never dodge a draw into a loss).
REP_ESCAPE_CP_TOLERANCE = 300
# Anti-draw: below this edge (engine POV) a position counts "balanced" and the
# bot may pay a small eval cost to keep playing instead of walking into a draw.
REP_BALANCED_CP = 250
# Clock safety: reserve kept off msQueda for network round-trip + move submit.
CLOCK_RESERVE_MS = 2_500
# Contempt (SF18 has no Contempt UCI option, so it is emulated here): in
# near-equal positions, pay a small eval cost to keep tension instead of
# trading into the sterile engine-vs-engine corridors that end in draws.
CONTEMPT_WINDOW_CP = 120
TRADE_PENALTY_CP = 25      # don't initiate exchanges in balanced positions
PAWN_PUSH_BONUS_CP = 8     # irreversible progress breaks rep loops & 50-move
CHECK_BONUS_CP = 6         # keep the initiative
HIGH_HALFMOVE = 60         # above this, resetting the counter becomes urgent
RESET_BONUS_CP = 35        # bonus for pawn move/capture when the counter is high
# Opening jitter: full-strength engines at fixed time are deterministic, so
# two identical engines walk the same draw corridor every game. Randomizing
# among near-equal opening moves diversifies the fight.
OPENING_JITTER_PLY = 20
OPENING_JITTER_CP = 20


def terminal_result_from_error(error: BaseException | str) -> str | None:
    """Return a result only when the server explicitly says a game is over.

    The allowlist is intentionally narrow: timeouts and unknown API failures
    remain fatal because opening another wager after an ambiguous response could
    create a duplicate entry.
    """
    message = str(error).lower()
    if "already ended" not in message and "game ended" not in message:
        return None
    if "draw" in message or "empate" in message or "tablas" in message:
        return "draw"
    if "won" in message or "winner" in message or "gano" in message or "ganó" in message:
        return "win"
    if "lost" in message or "loss" in message or "perdio" in message or "perdió" in message:
        return "loss"
    return "finished-unknown"


def is_illegal_move_error(error: BaseException | str) -> bool:
    """True when the server rejected our submitted move as illegal.

    Happens when /estado went stale after API flakes: the opponent already
    moved, so the chosen move is no longer legal. Recoverable by re-reading
    state and choosing again — no new wager is involved.
    """
    message = str(error).lower()
    return any(
        marker in message
        for marker in ("illegal move", "invalid move", "movimiento ilegal", "movimiento no válido", "movimiento invalido", "invalida", "inválida")
    )


class APIError(RuntimeError):
    """Game API error that keeps its HTTP status for retry classification."""

    def __init__(self, message: str, *, status_code: int | None = None, non_json: bool = False):
        super().__init__(message)
        self.status_code = status_code
        self.non_json = non_json

    @property
    def is_auth(self) -> bool:
        return "auth ditolak" in str(self) or self.status_code in (401, 403)

    @property
    def is_transient(self) -> bool:
        if self.is_auth:
            return False
        # Non-JSON bodies (HTML from edge/LB) are infra flakes regardless of
        # the status line, including 404 and even 200.
        if self.non_json:
            return True
        if self.status_code is None:
            # Network layer failures (timeout, connection reset, SSL) are transient.
            return True
        return self.status_code == 429 or self.status_code >= 500


@dataclass
class ChessQueueLock:
    handle: BinaryIO
    account: str


def acquire_chess_lock(
    account: str,
    *,
    stop_event=STOP,
    lock_path: Path = CHESS_LOCK_PATH,
    poll_seconds: float = 0.1,
) -> ChessQueueLock | None:
    """Serialize local mutating Chess sessions, across dashboard and CLI processes."""
    lock_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    handle = lock_path.open("a+b")
    waiting_logged = False
    while not stop_event.is_set():
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            handle.seek(0)
            handle.truncate()
            handle.write(f"{account}\n".encode("utf-8"))
            handle.flush()
            log(f"CHESS LOCK ACQUIRED | account={account}")
            return ChessQueueLock(handle, account)
        except BlockingIOError:
            if not waiting_logged:
                log(f"CHESS QUEUED | account={account} | waiting for local slot")
                waiting_logged = True
            stop_event.wait(max(0.02, poll_seconds))
    handle.close()
    log(f"CHESS QUEUE CANCELLED | account={account}")
    return None


def release_chess_lock(lock: ChessQueueLock | None) -> None:
    if lock is None:
        return
    try:
        fcntl.flock(lock.handle.fileno(), fcntl.LOCK_UN)
    finally:
        lock.handle.close()
    log(f"CHESS LOCK RELEASED | account={lock.account}")


def unwrap(response: Any) -> dict[str, Any]:
    """Validate the common URKO envelope and return its object payload."""
    if not isinstance(response, dict) or response.get("status") != "ok":
        detail = response.get("payload") if isinstance(response, dict) else response
        raise RuntimeError(str(detail or "invalid API response")[:240])
    payload = response.get("payload")
    if not isinstance(payload, dict):
        raise RuntimeError("URKO game API returned a non-object payload")
    return payload


def state_to_board(state: dict[str, Any]) -> chess.Board:
    """Convert URKO's compact Chess state into a python-chess board."""
    cells = state.get("t")
    if not isinstance(cells, str) or len(cells) != 64:
        raise ValueError("invalid URKO Chess board: expected 64 cells")
    ranks: list[str] = []
    for start in range(0, 64, 8):
        rank = cells[start : start + 8]
        out = ""
        empty = 0
        for piece in rank:
            if piece == ".":
                empty += 1
            else:
                if empty:
                    out += str(empty)
                    empty = 0
                out += piece
        if empty:
            out += str(empty)
        ranks.append(out)
    side = "w" if state.get("turno") == "b" else "b"
    castling = state.get("enr") if isinstance(state.get("enr"), str) else ""
    castling = castling or "-"
    ep_index = state.get("ap", -1)
    ep = "-"
    if isinstance(ep_index, int) and 0 <= ep_index < 64:
        # URKO index: a8=0. python-chess square: a1=0.
        ep = chr(ord("a") + ep_index % 8) + str(8 - ep_index // 8)
    halfmove = max(0, int(state.get("sc") or 0))
    ply = max(0, int(state.get("ply") or 0))
    fullmove = max(1, ply // 2 + 1)
    board = chess.Board(f"{'/'.join(ranks)} {side} {castling} {ep} {halfmove} {fullmove}")
    if not board.is_valid():
        raise ValueError(f"invalid URKO Chess position: {board.status()}")
    return board


def server_legal_moves(board: chess.Board, legal_uci: Any) -> list[chess.Move]:
    """Parse and validate the server-provided UCI allowlist."""
    if not isinstance(legal_uci, list):
        raise ValueError("Chess state has no server legal-move list")
    moves: list[chess.Move] = []
    for raw in legal_uci:
        try:
            move = chess.Move.from_uci(str(raw))
        except ValueError:
            continue
        if move in board.legal_moves:
            moves.append(move)
    if legal_uci and not moves:
        raise ValueError("server/client legal moves do not intersect")
    return moves


def find_stockfish(explicit: str | None = None) -> str:
    candidates = (explicit,) if explicit else DEFAULT_ENGINE_PATHS
    for candidate in candidates:
        if not candidate:
            continue
        path = Path(candidate)
        if path.is_absolute() and path.is_file() and path.stat().st_mode & 0o111:
            return str(path)
        if not path.is_absolute():
            import shutil

            found = shutil.which(candidate)
            if found:
                return found
    raise FileNotFoundError("UCI engine tidak ditemukan; pasang Stockfish atau pakai --engine")


def configure_engine(
    engine: chess.engine.SimpleEngine,
    *,
    threads: int,
    hash_mb: int,
) -> dict[str, Any]:
    """Apply a full-strength, fixed-time Stockfish profile."""
    values: dict[str, Any] = {}
    if "Threads" in engine.options:
        values["Threads"] = max(1, threads)
    if "Hash" in engine.options:
        values["Hash"] = max(1, hash_mb)
    if "Skill Level" in engine.options:
        values["Skill Level"] = 20
    if "UCI_LimitStrength" in engine.options:
        values["UCI_LimitStrength"] = False
    if values:
        engine.configure(values)
    return values


def urko_rep_key(board: chess.Board) -> str:
    """Reproduce the server's repetition key: ``t|turno|enr|ap``.

    The URKO engine counts threefold repetitions on
    ``t + '|' + turno + '|' + enr + '|' + ap`` (board cells, side to move,
    castling rights, en-passant target index with a8=0).  Matching it exactly
    is what lets the bot predict ``tablas_repeticion`` before submitting.
    """
    t = "".join(
        "." * int(ch) if ch.isdigit() else ch
        for ch in board.board_fen().replace("/", "")
    )
    turno = "b" if board.turn == chess.WHITE else "n"
    enr = board.fen().split()[2]
    if enr == "-":
        enr = ""
    ep = board.ep_square
    ap = -1 if ep is None else (7 - chess.square_rank(ep)) * 8 + chess.square_file(ep)
    return f"{t}|{turno}|{enr}|{ap}"


def server_material_dead(board: chess.Board) -> bool:
    """Replica of the server's ``materialMuerto`` draw rule.

    Dead material = kings plus at most ONE minor piece in total (K vs K,
    K+N vs K, K+B vs K).  Note python-chess' ``is_insufficient_material`` is
    stricter (it also treats KNN vs K as drawn) — the server would keep
    playing there, so we must use this rule instead.
    """
    minors = 0
    for piece in board.piece_map().values():
        if piece.piece_type == chess.KING:
            continue
        if piece.piece_type in (chess.KNIGHT, chess.BISHOP):
            minors += 1
            if minors > 1:
                return False
            continue
        return False
    return True


class UrkoGameClient:
    def __init__(self, init_data: str, *, dry_run: bool = False):
        self.init_data = init_data
        self.dry_run = dry_run
        self.face_index = 0
        self.http = requests.Session()
        self.http.headers.update(
            {
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Origin": "https://game.urko.io",
                "Referer": "https://game.urko.io/",
                "User-Agent": "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 Chrome/131 Mobile Safari/537.36",
                "launch-params": init_data,
            }
        )

    @staticmethod
    def safe_error(value: Any) -> str:
        text = str(value)
        if any(marker in text for marker in ("query_id=", "launch-params", "launchParams")):
            return "authentication/network error (detail disensor)"
        return text[:240]

    def close(self) -> None:
        self.http.close()

    def post(self, route: str, body: dict[str, Any] | None = None, *, mutating: bool = False) -> dict[str, Any]:
        if self.dry_run and mutating:
            raise RuntimeError(f"DRY-RUN blocked mutating game endpoint: {route}")
        last_error: Exception | None = None
        for attempt in range(1, 5):
            face = API_FACES[(self.face_index + attempt - 1) % len(API_FACES)]
            try:
                response = self.http.post(f"{face}/v1/game/{route}", json=body or {}, timeout=25)
                status = response.status_code
                try:
                    envelope = response.json()
                except ValueError as exc:
                    # Non-JSON body (HTML from edge/LB) is an infra flake even on
                    # 404/200; keep the status so the classifier can retry it.
                    raise APIError(f"HTTP {status}: non-JSON response", status_code=status, non_json=True) from exc
                if status in (401, 403):
                    raise APIError("auth ditolak/kedaluwarsa; buka ulang Mini App", status_code=status)
                if status == 429 or status >= 500:
                    raise APIError(f"HTTP {status}", status_code=status)
                if status >= 400:
                    raise APIError(f"HTTP {status}: {self.safe_error(envelope)}", status_code=status)
                try:
                    payload = unwrap(envelope)
                except RuntimeError as exc:
                    # Matchmaking can briefly lock its table allocator. No wager is
                    # charged on this response, and retrying is explicitly requested.
                    if "table busy" in str(exc).lower() or "retry" in str(exc).lower():
                        raise requests.HTTPError(str(exc)) from exc
                    raise
                self.face_index = (self.face_index + attempt - 1) % len(API_FACES)
                return payload
            except (requests.RequestException, RuntimeError) as exc:
                last_error = exc
                # Status-aware classification: auth always fatal; infra flakes
                # (non-JSON bodies, network errors, 429/5xx) get retried; other
                # explicit domain errors (JSON 4xx) stay fatal.
                if isinstance(exc, APIError):
                    fatal = exc.is_auth or not exc.is_transient
                else:
                    fatal = not isinstance(exc, requests.RequestException)
                if fatal or attempt == 4:
                    raise
                delay = min(15, 2**attempt) + random.uniform(0.2, 0.8)
                log(f"Game API transient: {self.safe_error(exc)}; retry {attempt}/4 dalam {delay:.1f}s")
                STOP.wait(delay)
        raise RuntimeError(self.safe_error(last_error or "unknown game API error"))

    def lobby(self) -> dict[str, Any]:
        return self.post("mias", {})

    def state(self, game_id: Any) -> dict[str, Any]:
        return self.post("estado", {"partidaId": game_id})

    def enter_chess(self, bet: int) -> dict[str, Any]:
        return self.post(
            "entrar",
            {"juego": "ajedrez", "modo": "rapida", "apuesta": bet},
            mutating=True,
        )

    def move(self, game_id: Any, uci: str) -> dict[str, Any]:
        return self.post("mover", {"partidaId": game_id, "jugada": uci}, mutating=True)


@dataclass
class ChessResult:
    game_id: str
    status: str
    result: str
    gold_before: int
    gold_after: int
    moves: int
    seat: int | None = None
    opponent_bot: bool | None = None
    motivo: str | None = None

    @property
    def gold_delta(self) -> int:
        return self.gold_after - self.gold_before


def chess_state_path(account: str) -> Path:
    return DATA_DIR / f".chess-state.{safe_account(account)}.json"


def chess_history_path(account: str) -> Path:
    return DATA_DIR / f"chess-history.{safe_account(account)}.jsonl"


def append_game_history(account: str, record: dict[str, Any], path: Path | None = None) -> None:
    """Persist one finished game as JSONL for durable win-rate analytics."""
    target = path or chess_history_path(account)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")


def load_chess_state(account: str, state_path: Path | None = None) -> dict[str, Any]:
    path = state_path or chess_state_path(account)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {"version": 1, "games_claimed": 0, "games_completed": 0, "active_game_id": None}
    if not isinstance(raw, dict):
        return {"version": 1, "games_claimed": 0, "games_completed": 0, "active_game_id": None}
    return {
        "version": 1,
        "games_claimed": int(raw.get("games_claimed") or 0),
        "games_completed": int(raw.get("games_completed") or 0),
        "active_game_id": raw.get("active_game_id"),
    }


def save_chess_state(account: str, state: dict[str, Any], state_path: Path | None = None) -> None:
    """Atomic write so a crash mid-write never corrupts the budget ledger."""
    path = state_path or chess_state_path(account)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


class UrkoChessRunner:
    def __init__(
        self,
        client: UrkoGameClient,
        engine_path: str,
        *,
        think_time: float = 1.0,
        poll_seconds: float = 1.0,
        game_timeout: float = 1_800,
        threads: int = 2,
        hash_mb: int = 128,
        anti_draw: bool = True,
        dynamic_think: bool = True,
        contempt: bool = True,
    ):
        self.client = client
        self.think_time = max(0.03, min(15.0, think_time))
        self.poll_seconds = max(0.25, poll_seconds)
        self.game_timeout = max(30.0, game_timeout)
        self.anti_draw = anti_draw
        self.dynamic_think = dynamic_think
        self.contempt = contempt
        self._draw_avoided = 0
        self._contempt_used = 0
        self.engine = chess.engine.SimpleEngine.popen_uci(engine_path, timeout=120)
        self.engine_name = str(self.engine.id.get("name") or Path(engine_path).name)
        configure_engine(
            self.engine,
            threads=max(1, min(12, threads)),
            hash_mb=max(1, min(2_048, hash_mb)),
        )

    def close(self) -> None:
        try:
            self.engine.quit()
        except Exception:
            pass

    @staticmethod
    def active_chess_games(lobby: dict[str, Any]) -> list[dict[str, Any]]:
        games = lobby.get("partidas") or []
        if not isinstance(games, list):
            return []
        return [
            game
            for game in games
            if isinstance(game, dict)
            and str(game.get("juego") or game.get("game") or "").lower() in ("ajedrez", "chess")
        ]

    def choose_move(self, state: dict[str, Any]) -> str:
        board_state = state.get("tablero")
        if not isinstance(board_state, dict) or board_state.get("g") != "clasico":
            raise ValueError("server state is not an URKO Chess board")
        board = state_to_board(board_state)
        allowed = server_legal_moves(board, state.get("legales"))
        if not allowed:
            raise ValueError("no legal Chess moves available")
        if len(allowed) == 1:
            return allowed[0].uci()
        # Clock safety (P1): msQueda is the remaining clock of the player to
        # move. Under the panic threshold there is no time left to search —
        # any legal move beats losing on time.
        ms_queda = state.get("msQueda")
        if isinstance(ms_queda, (int, float)) and 0 < ms_queda < 1_200:
            move = allowed[0]
            log(f"CHESS CLOCK PANIC | msQueda={int(ms_queda)}ms → langkah darurat {move.uci()} (engine dilewati)")
            return move.uci()
        base_think = self.think_budget(board, int(board_state.get("ply") or 0), ms_queda)
        if not self.anti_draw:
            return self._engine_best(board, allowed, base_think)
        # Anti-draw (P3): replicate the server's draw rules BEFORE submitting
        # so a move that hands the opponent tablas_repeticion / tablas_sin_comer /
        # tablas_material is swapped for the best non-drawing alternative.
        rep = board_state.get("rep")
        rep = rep if isinstance(rep, dict) else {}
        primary = self._multipv(board, allowed, base_think, multipv=5)
        if not primary:
            return self._engine_best(board, allowed, base_think)
        best_move, best_cp = primary[0]
        best_count = self._rep_count_after(board, best_move, rep)
        best_draws = self._leads_to_server_draw(board, best_move, rep)
        # Losing badly: a draw is a good result — a move that DIRECTLY
        # completes a server draw rule (threefold/stalemate/50-move/material)
        # is a forced 0.5, always worth more than playing out the loss.
        if best_cp <= -REP_BALANCED_CP:
            deep_think = min(max(base_think, REP_DEEP_SECONDS), self._clock_cap(ms_queda))
            deep = self._multipv(board, allowed, deep_think, multipv=5) or primary
            draw_moves = [
                (cp, move) for move, cp in deep
                if self._leads_to_server_draw(board, move, rep)
            ]
            if draw_moves:
                draw_moves.sort(key=lambda item: -item[0])
                cp, move = draw_moves[0]
                log(f"ANTI-DRAW | posisi kalah, paksa draw; {move.uci()} (cp={cp:+d})")
                return move.uci()
            log(f"Chess: posisi kalah tanpa jalur draw; mainkan best (cp={best_cp:+d})")
            return best_move.uci()
        if best_count <= 1 and not best_draws:
            # Best move is fresh (no revisit) and triggers no server draw.
            # In balanced positions contempt may still swap it for a move that
            # keeps tension instead of drifting down a sterile draw corridor.
            if self.contempt:
                picked = self._contempt_pick(board, primary, rep, best_move, best_cp, ply=int(board_state.get("ply") or 0))
                if picked is not None:
                    return picked
            return best_move.uci()
        # Best move revisits a position or directly triggers a draw while the
        # position is playable: re-search deeper and prefer moves that keep
        # the game alive. A move reaching a position already seen ONCE (count
        # 2) lets the OPPONENT complete the third occurrence next move and
        # force tablas_repeticion, so it is penalized too — only moves
        # triggering a draw directly are hard-blocked; the rest are ranked by
        # (occurrence count, -cp).
        deep_think = min(max(base_think, REP_DEEP_SECONDS), self._clock_cap(ms_queda))
        deep = self._multipv(board, allowed, deep_think, multipv=5) or primary
        usable = [
            (self._rep_count_after(board, move, rep), move, cp)
            for move, cp in deep
            if not self._leads_to_server_draw(board, move, rep)
        ]
        if usable:
            usable.sort(key=lambda item: (item[0], -item[2]))
            count, move, cp = usable[0]
            # Economics: a draw banks 0 Gold while a loss costs the full bet, so
            # when the best move actually hands the server a draw (a direct
            # threefold now, or a revisit the opponent can complete next move),
            # escaping into a still-playable position is worth paying far more
            # than the normal tolerance. The only hard limit is that we must not
            # dodge a draw into a losing position: the escape is gated on the
            # alternative staying at or above -REP_BALANCED_CP.
            escaping_draw = best_draws or best_count >= 3
            stays_playable = cp >= -REP_BALANCED_CP
            tolerance = REP_ESCAPE_CP_TOLERANCE if (escaping_draw and stays_playable) else REP_CP_TOLERANCE
            improves = count < best_count or (count == best_count and cp > best_cp)
            # When the best move is a certain draw, ANY playable non-drawing
            # alternative beats it — it need not also reduce the rep count.
            worth_playing_on = improves or (escaping_draw and stays_playable)
            if worth_playing_on and cp >= best_cp - tolerance:
                label = "hindari draw server" if count <= 1 else "kurangi risiko repetisi"
                log(
                    f"ANTI-DRAW | {label}; {move.uci()} "
                    f"(rep={count}, Δcp={cp - best_cp:+d} dari best, tol={tolerance})"
                )
                self._draw_avoided += 1
                return move.uci()
            log(f"ANTI-DRAW | alternatif terlalu mahal; mainkan best {best_move.uci()} (rep={best_count})")
            return best_move.uci()
        log("ANTI-DRAW | tidak ada alternatif layak; draw diterima")
        return best_move.uci()

    def think_budget(self, board: chess.Board, ply: int, ms_queda: Any) -> float:
        """Dynamic think time (P4): fast in opening/simple endgame, full in
        the middlegame, always capped by the remaining clock."""
        if self.dynamic_think:
            pieces = len(board.piece_map())
            if ply <= 16:
                budget = min(self.think_time, 1.5)
            elif pieces <= 8:
                budget = min(self.think_time, 2.0)
            else:
                budget = self.think_time
            budget = max(0.2, budget)
        else:
            budget = self.think_time
        return max(0.05, min(budget, self._clock_cap(ms_queda)))

    @staticmethod
    def _clock_cap(ms_queda: Any) -> float:
        """Never let the engine eat the whole clock: keep a network reserve."""
        if isinstance(ms_queda, (int, float)) and ms_queda > 0:
            return max(0.05, ms_queda / 1000 - CLOCK_RESERVE_MS / 1000)
        return float("inf")

    def _contempt_pick(
        self,
        board: chess.Board,
        primary: list[tuple[chess.Move, int]],
        rep: dict[str, Any],
        best_move: chess.Move,
        best_cp: int,
        *,
        ply: int,
    ) -> str | None:
        """Emulated contempt (Stockfish 18 has no Contempt UCI option).

        In balanced positions a full-strength engine converges on sterile
        trades and repetition corridors — the data shows that is exactly how
        our draws happen against engine-like opponents. This re-ranks the
        multipv candidates with a small contempt score that rewards
        irreversible progress (pawn pushes, checks, resetting a high
        halfmove counter) and penalizes premature trades. In the opening it
        jitters among near-equal moves so two identical engines stop walking
        the same draw line every game.

        Returns a uci string to play instead of ``best_move``, or None to
        keep the engine's top choice. Never pays more than
        CONTEMPT_WINDOW_CP and never plays a move that triggers a server
        draw or hands the opponent a forced repetition.
        """
        if best_cp > REP_BALANCED_CP:
            return None  # clearly winning: play the cleanest continuation
        candidates: list[tuple[int, chess.Move, int]] = []
        for move, cp in primary:
            if cp < best_cp - CONTEMPT_WINDOW_CP:
                continue  # never pay more than the window to keep tension
            if self._rep_count_after(board, move, rep) >= 2:
                continue  # would let the opponent force tablas_repeticion
            if self._leads_to_server_draw(board, move, rep):
                continue
            bonus = 0
            if board.is_capture(move):
                bonus -= TRADE_PENALTY_CP
            if board.piece_at(move.from_square) == chess.Piece(chess.PAWN, board.turn):
                bonus += PAWN_PUSH_BONUS_CP
            board.push(move)
            try:
                gives_check = board.is_check()
                resets_counter = board.halfmove_clock == 0
            finally:
                board.pop()
            if gives_check:
                bonus += CHECK_BONUS_CP
            if board.halfmove_clock >= HIGH_HALFMOVE and resets_counter:
                bonus += RESET_BONUS_CP
            candidates.append((cp + bonus, move, cp))
        if not candidates:
            return None
        if ply <= OPENING_JITTER_PLY:
            top_score = max(item[0] for item in candidates)
            pool = [item for item in candidates if item[0] >= top_score - OPENING_JITTER_CP]
            if len(pool) > 1:
                score, move, cp = random.choice(pool)
                if move != best_move:
                    log(f"CONTEMPT | opening jitter {move.uci()} (adjusted={score:+d}, raw cp={cp:+d})")
                    self._contempt_used += 1
                    return move.uci()
                return None
        ranked = max(candidates, key=lambda item: item[0])
        best_adjusted = next((score for score, move, _ in candidates if move == best_move), None)
        if best_adjusted is None or ranked[1] == best_move or ranked[0] <= best_adjusted:
            return None
        log(
            f"CONTEMPT | jaga tensi; {ranked[1].uci()} "
            f"(adjusted={ranked[0]:+d} vs best {best_adjusted:+d}, raw cp={ranked[2]:+d})"
        )
        self._contempt_used += 1
        return ranked[1].uci()

    @staticmethod
    def _rep_count_after(board: chess.Board, move: chess.Move, rep: dict[str, Any]) -> int:
        """How many times the position AFTER ``move`` has occurred per the
        server's rep dict, counting the occurrence this move would add."""
        board.push(move)
        try:
            return int(rep.get(urko_rep_key(board)) or 0) + 1
        finally:
            board.pop()

    @staticmethod
    def _leads_to_server_draw(board: chess.Board, move: chess.Move, rep: dict[str, Any]) -> bool:
        """True when submitting ``move`` triggers any server-side draw rule.

        Order mirrors the server's ``fin()``: mate/stalemate first (mate wins
        over everything, stalemate is a draw), then 50-move (sc>=100), dead
        material, and finally threefold repetition via the server rep dict.
        """
        board.push(move)
        try:
            if board.is_checkmate():
                return False
            if board.is_stalemate():
                return True
            if board.halfmove_clock >= 100:
                return True
            if server_material_dead(board):
                return True
            if (rep.get(urko_rep_key(board)) or 0) + 1 >= 3:
                return True
            return False
        finally:
            board.pop()

    @staticmethod
    def _info_cp(info: Any, turn: chess.Color) -> int:
        score = info.get("score")
        if score is None:
            return 0
        cp = score.pov(turn).score(mate_score=10_000)
        return 0 if cp is None else int(cp)

    def _multipv(
        self,
        board: chess.Board,
        allowed: list[chess.Move],
        seconds: float,
        *,
        multipv: int = 5,
    ) -> list[tuple[chess.Move, int]]:
        """Ranked (move, cp-from-our-pov) candidates restricted to the server
        allowlist. Returns [] when the engine call fails so the caller can
        fall back to a plain play() search."""
        try:
            infos = self.engine.analyse(
                board,
                chess.engine.Limit(time=max(0.05, seconds)),
                multipv=min(multipv, max(1, len(allowed))),
                root_moves=allowed,
            )
        except (chess.engine.EngineError, RuntimeError, ValueError) as exc:
            log(f"Chess: multipv gagal ({UrkoGameClient.safe_error(exc)}); fallback play()")
            return []
        ranked: list[tuple[chess.Move, int]] = []
        seen: set[chess.Move] = set()
        for info in infos if isinstance(infos, list) else [infos]:
            pv = info.get("pv") or []
            if not pv or pv[0] not in allowed or pv[0] in seen:
                continue
            seen.add(pv[0])
            ranked.append((pv[0], self._info_cp(info, board.turn)))
        return ranked

    def _engine_best(self, board: chess.Board, allowed: list[chess.Move], seconds: float) -> str:
        result = self.engine.play(
            board,
            chess.engine.Limit(time=seconds),
            root_moves=allowed,
        )
        if result.move not in allowed:
            raise RuntimeError("engine selected a move outside server allowlist")
        return result.move.uci()

    @staticmethod
    def game_meta(state: dict[str, Any]) -> dict[str, Any]:
        """Extract seat, opponent type, and ending reason from a state payload."""
        seat = state.get("miAsiento")
        opponent_bot: bool | None = None
        players = state.get("jugadores") or []
        if isinstance(players, list):
            for player in players:
                if isinstance(player, dict) and player.get("asiento") != seat and "esBot" in player:
                    opponent_bot = bool(player.get("esBot"))
        fin = state.get("fin")
        motivo = fin.get("motivo") if isinstance(fin, dict) else None
        return {"seat": seat, "opponent_bot": opponent_bot, "motivo": motivo}

    @staticmethod
    def result_name(state: dict[str, Any]) -> str:
        seat = state.get("miAsiento")
        players = state.get("jugadores") or []
        if isinstance(players, list):
            mine = next((p for p in players if isinstance(p, dict) and p.get("asiento") == seat), None)
            if mine and mine.get("resultado"):
                raw = str(mine["resultado"]).lower()
                return {
                    "gano": "win",
                    "ganó": "win",
                    "perdio": "loss",
                    "perdió": "loss",
                    "empate": "draw",
                    "tablas": "draw",
                }.get(raw, raw)
        fin = state.get("fin") or {}
        winner = fin.get("ganadorUserId") if isinstance(fin, dict) else None
        if winner is None:
            return "draw"
        return "finished"

    def play_game(
        self,
        game_id: Any,
        gold_before: int,
        *,
        on_matched: Callable[[], None] | None = None,
    ) -> ChessResult:
        started = time.monotonic()
        submitted = 0
        last_ply = -1
        waiting_logged = False
        matched_notified = False

        def recover_terminal_error(error: BaseException) -> ChessResult | None:
            result = terminal_result_from_error(error)
            if result is None:
                return None
            # State/move requests can race a terminal opponent move. The server
            # explicitly confirmed finality, so do one read-only lobby refresh.
            # Never retry the move or re-enter Chess here.
            lobby = self.client.lobby()
            gold_after = int(lobby.get("gold") or 0)
            log(
                f"CHESS RECOVERED TERMINAL | game={game_id} | result={result} | "
                f"reason={UrkoGameClient.safe_error(error)}"
            )
            return ChessResult(str(game_id), "finished", result, gold_before, gold_after, submitted)

        while not STOP.is_set():
            if time.monotonic() - started > self.game_timeout:
                lobby = self.client.lobby()
                return ChessResult(str(game_id), "pending", "timeout-left-active", gold_before, int(lobby.get("gold") or 0), submitted)
            try:
                state = self.client.state(game_id)
            except RuntimeError as exc:
                recovered = recover_terminal_error(exc)
                if recovered is not None:
                    return recovered
                raise
            status = str(state.get("estado") or "")
            if status == "buscando":
                if not waiting_logged:
                    log(f"Chess #{game_id}: mencari lawan...")
                    waiting_logged = True
                STOP.wait(self.poll_seconds)
                continue
            if status == "fin" or state.get("fin"):
                lobby = self.client.lobby()
                gold_after = int(lobby.get("gold") or state.get("miGold") or 0)
                meta = self.game_meta(state)
                return ChessResult(
                    str(game_id),
                    "finished",
                    self.result_name(state),
                    gold_before,
                    gold_after,
                    submitted,
                    seat=meta["seat"],
                    opponent_bot=meta["opponent_bot"],
                    motivo=meta["motivo"],
                )
            if status != "jugando":
                STOP.wait(self.poll_seconds)
                continue
            if not matched_notified:
                matched_notified = True
                log(f"CHESS MATCHED | game={game_id} | local matchmaking slot released")
                if on_matched is not None:
                    on_matched()
            board_state = state.get("tablero") or {}
            ply = int(board_state.get("ply") or 0) if isinstance(board_state, dict) else -1
            my_turn = str(state.get("turno")) == str(state.get("miAsiento"))
            if my_turn and ply != last_ply:
                response = None
                for illegal_retry in range(3):
                    move = self.choose_move(state)
                    log(f"Chess #{game_id}: ply={ply} {self.engine_name} → {move}")
                    try:
                        response = self.client.move(game_id, move)
                        break
                    except RuntimeError as exc:
                        recovered = recover_terminal_error(exc)
                        if recovered is not None:
                            return recovered
                        # Stale-state illegal move: the opponent moved during API
                        # flake retries. Re-read state and choose again (max 2).
                        if is_illegal_move_error(exc) and illegal_retry < 2:
                            log(f"Chess #{game_id}: illegal move ditolak; baca ulang state ({illegal_retry + 1}/2)")
                            state = self.client.state(game_id)
                            if str(state.get("estado") or "") != "jugando":
                                break
                            board_state = state.get("tablero") or {}
                            ply = int(board_state.get("ply") or 0) if isinstance(board_state, dict) else -1
                            my_turn = str(state.get("turno")) == str(state.get("miAsiento"))
                            if not my_turn or ply == last_ply:
                                break
                            continue
                        raise
                if response is None:
                    # State moved on (opponent's turn / game ended); let the loop re-poll.
                    STOP.wait(self.poll_seconds)
                    continue
                submitted += 1
                last_ply = ply
                if response.get("fin"):
                    # /mover may only return a compact `fin`; /estado contains my
                    # authoritative resultado (gano/perdio) and ending reason.
                    final_state = self.client.state(game_id)
                    lobby = self.client.lobby()
                    meta = self.game_meta(final_state)
                    return ChessResult(
                        str(game_id),
                        "finished",
                        self.result_name(final_state),
                        gold_before,
                        int(lobby.get("gold") or response["fin"].get("gold") or 0),
                        submitted,
                        seat=meta["seat"],
                        opponent_bot=meta["opponent_bot"],
                        motivo=meta["motivo"],
                    )
            STOP.wait(self.poll_seconds)
        lobby = self.client.lobby()
        return ChessResult(str(game_id), "pending", "stopped-left-active", gold_before, int(lobby.get("gold") or 0), submitted)

    def run(
        self,
        *,
        games: int,
        bet: int,
        reserve: int,
        account: str = "default",
        lock_path: Path = CHESS_LOCK_PATH,
        reset_budget: bool = True,
        state_path: Path | None = None,
        history_path: Path | None = None,
    ) -> list[ChessResult]:
        if games < 0:
            raise ValueError("games cannot be negative")
        if bet < MIN_CHESS_BET:
            raise ValueError(f"minimum fast Chess bet is {MIN_CHESS_BET:,} Gold")
        results: list[ChessResult] = []
        state = load_chess_state(account, state_path)
        if reset_budget:
            # A manually launched campaign starts a fresh budget. Only an
            # auto-restart (--continue-budget) inherits the saved ledger so a
            # crash cannot turn a 400-game budget into unlimited exposure.
            state["games_claimed"] = 0
            state["games_completed"] = 0
            state["active_game_id"] = None
            save_chess_state(account, state, state_path)
            log(f"CHESS BUDGET RESET | account={account} | campaign {games} games")
        elif state["games_claimed"] > 0:
            log(f"CHESS BUDGET RESUME | account={account} | {state['games_claimed']}/{games} claimed, {state['games_completed']} completed")
        lobby = self.client.lobby()
        active = self.active_chess_games(lobby)
        for game in active:
            if STOP.is_set():
                break
            game_id = game.get("partidaId") or game.get("id")
            if game_id is None:
                continue
            # An active game already carries a wager, so finishing it is never
            # new exposure: always resume it, regardless of remaining budget.
            # We only record the slot so a restart cannot re-claim it.
            if str(state.get("active_game_id")) != str(game_id):
                state["games_claimed"] += 1
                state["active_game_id"] = str(game_id)
                save_chess_state(account, state, state_path)
            queue_lock = acquire_chess_lock(account, lock_path=lock_path)
            if queue_lock is None:
                break

            def release_resumed_matchmaking_slot() -> None:
                nonlocal queue_lock
                release_chess_lock(queue_lock)
                queue_lock = None

            try:
                log(f"CHESS SEARCHING | account={account} | checking active game #{game_id}")
                log(f"Melanjutkan Chess aktif #{game_id} | budget {state['games_claimed']}/{games}")
                result = self.play_game(
                    game_id,
                    int(lobby.get("gold") or 0),
                    on_matched=release_resumed_matchmaking_slot,
                )
            finally:
                release_resumed_matchmaking_slot()
            results.append(result)
            append_game_history(account, {
                "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "game_id": result.game_id,
                "status": result.status,
                "result": result.result,
                "gold_delta": result.gold_delta,
                "moves": result.moves,
                "seat": result.seat,
                "opponent_bot": result.opponent_bot,
                "motivo": result.motivo,
                "bet": bet,
            }, history_path)
            state["games_completed"] += 1
            state["active_game_id"] = None
            save_chess_state(account, state, state_path)
            lobby = self.client.lobby()

        while state["games_claimed"] < games and not STOP.is_set():
            # Previous run's in-flight game no longer on the server: drop the
            # stale pointer; its slot stays claimed (entry was wagered).
            state["active_game_id"] = None
            save_chess_state(account, state, state_path)
            gold = int(lobby.get("gold") or 0)
            if gold - bet < reserve:
                log(f"Chess berhenti: Gold {gold:,} - bet {bet:,} akan melewati reserve {reserve:,}")
                break
            queue_lock = acquire_chess_lock(account, lock_path=lock_path)
            if queue_lock is None:
                break

            def release_matchmaking_slot() -> None:
                nonlocal queue_lock
                release_chess_lock(queue_lock)
                queue_lock = None

            try:
                log(f"CHESS SEARCHING | account={account} | local slot locked")
                entered = self.client.enter_chess(bet)
                game_id = entered.get("partidaId")
                if game_id is None:
                    raise RuntimeError("enter Chess succeeded without partidaId")
                # Claim the budget slot the moment the wager is confirmed.
                state["games_claimed"] += 1
                state["active_game_id"] = str(game_id)
                save_chess_state(account, state, state_path)
                after_entry = int(entered.get("gold") if entered.get("gold") is not None else gold - bet)
                log(f"Chess game {state['games_claimed']}/{games} #{game_id}: bet={bet:,}, Gold setelah entry={after_entry:,}")
                result = self.play_game(
                    game_id,
                    gold,
                    on_matched=release_matchmaking_slot,
                )
            finally:
                # Covers stop/timeout/error before the server ever reports `jugando`.
                release_matchmaking_slot()
            results.append(result)
            append_game_history(account, {
                "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "game_id": result.game_id,
                "status": result.status,
                "result": result.result,
                "gold_delta": result.gold_delta,
                "moves": result.moves,
                "seat": result.seat,
                "opponent_bot": result.opponent_bot,
                "motivo": result.motivo,
                "bet": bet,
            }, history_path)
            state["games_completed"] += 1
            state["active_game_id"] = None
            save_chess_state(account, state, state_path)
            log(
                f"Chess #{game_id}: {result.status}/{result.result}, moves={result.moves}, "
                f"Gold {result.gold_before:,} → {result.gold_after:,} (Δ {result.gold_delta:+,}) "
                f"| lawan={'bot' if result.opponent_bot else 'manusia' if result.opponent_bot is False else 'tidak diketahui'}"
                f"{' | alasan=' + str(result.motivo) if result.motivo else ''}"
            )
            lobby = self.client.lobby()
            if result.status != "finished":
                break
        log(f"CHESS SESSION COMPLETE | account={account} | budget {state['games_claimed']}/{games} claimed, {state['games_completed']} completed")
        return results


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Play URKO fast Chess with local Stockfish")
    p.add_argument("--account", default="default")
    p.add_argument("--games", type=int, default=1, help="new games to open; existing Chess games are resumed first")
    p.add_argument("--bet", type=int, default=MIN_CHESS_BET)
    p.add_argument("--reserve-gold", type=int, default=0)
    p.add_argument("--engine", help="UCI engine executable; default prefers user-local Stockfish 18")
    p.add_argument("--threads", type=int, default=2, choices=range(1, 13))
    p.add_argument("--hash-mb", type=int, default=128, choices=range(1, 2_049))
    p.add_argument("--think-seconds", type=float, default=1.0, help="budget think time maksimum per langkah (detik); think dinamis menyesuaikan fase game dan sisa jam")
    p.add_argument("--poll-seconds", type=float, default=1.0)
    p.add_argument("--game-timeout-minutes", type=float, default=30)
    p.add_argument("--dry-run", action="store_true", help="read lobby only; never enters/moves")
    p.add_argument("--continue-budget", action="store_true", help="auto-restart: lanjutkan ledger budget yang tersimpan (manual start tidak memakai ini sehingga budget di-reset)")
    p.add_argument("--no-anti-draw", action="store_true", help="matikan penghindaran draw (standar: aktif, hindari tablas_repeticion/sin_comer/material)")
    p.add_argument("--no-dynamic-think", action="store_true", help="matikan think time dinamis; pakai think-seconds flat untuk semua posisi")
    p.add_argument("--no-contempt", action="store_true", help="matikan contempt emulation (standar: aktif, jaga tensi di posisi seimbang + opening jitter)")
    return p


def main() -> int:
    args = build_parser().parse_args()
    account = safe_account(args.account)
    credential = cred_file(account)
    if not credential.exists():
        raise SystemExit(f"Credential tidak ditemukan: {credential}")
    init_data = parse_init_data(credential.read_text(encoding="utf-8"))
    client = UrkoGameClient(init_data, dry_run=args.dry_run)

    def stop_handler(signum, frame):
        if not STOP.is_set():
            log("Stop diterima; game aktif tidak di-resign agar taruhan tidak dibuang")
        STOP.set()

    signal.signal(signal.SIGINT, stop_handler)
    signal.signal(signal.SIGTERM, stop_handler)
    try:
        lobby = client.lobby()
        log(f"Chess lobby | account={account} | Gold={int(lobby.get('gold') or 0):,} | playing={lobby.get('playing', '?')}")
        if args.dry_run:
            return 0
        engine_path = find_stockfish(args.engine)
        runner = UrkoChessRunner(
            client,
            engine_path,
            think_time=args.think_seconds,
            poll_seconds=args.poll_seconds,
            game_timeout=args.game_timeout_minutes * 60,
            threads=args.threads,
            hash_mb=args.hash_mb,
            anti_draw=not args.no_anti_draw,
            dynamic_think=not args.no_dynamic_think,
            contempt=not args.no_contempt,
        )
        try:
            runner.run(
                games=args.games,
                bet=args.bet,
                reserve=max(0, args.reserve_gold),
                account=account,
                reset_budget=not args.continue_budget,
            )
        finally:
            runner.close()
        return 0
    finally:
        client.close()


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ValueError, RuntimeError, OSError, chess.engine.EngineError) as exc:
        print(f"Error: {UrkoGameClient.safe_error(exc)}", file=sys.stderr)
        raise SystemExit(2)
