import pathlib
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import MagicMock, patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import chess
import chess.engine

from urko_chess import (
    MIN_CHESS_BET,
    APIError,
    ChessResult,
    UrkoChessRunner,
    acquire_chess_lock,
    append_game_history,
    build_parser,
    chess_history_path,
    chess_state_path,
    configure_engine,
    find_stockfish,
    is_illegal_move_error,
    load_chess_state,
    release_chess_lock,
    save_chess_state,
    server_legal_moves,
    server_material_dead,
    state_to_board,
    terminal_result_from_error,
    unwrap,
    urko_rep_key,
)


INITIAL_STATE = {
    "v": 1,
    "g": "clasico",
    "t": "rnbqkbnr" + "pppppppp" + "." * 32 + "PPPPPPPP" + "RNBQKBNR",
    "turno": "b",
    "enr": "KQkq",
    "ap": -1,
    "sc": 0,
    "rep": {},
    "ply": 0,
}


class FakeEngine:
    options = {}

    def __init__(self, move="e2e4", options=None, analyses=None):
        self.options = options or {}
        self.root_moves = None
        self.play_calls = 0
        self.analyse_calls = []
        self.analyses = analyses  # list[(uci, cp)]; None → derive from move
        # play() mirrors the primary candidate so anti-draw-off and fallback
        # paths agree with the multipv ranking.
        primary = analyses[0][0] if analyses else move
        self.move = chess.Move.from_uci(primary)
        self.configured = None
        self.closed = False

    def configure(self, values):
        self.configured = values

    def play(self, board, limit, root_moves=None):
        self.play_calls += 1
        self.root_moves = root_moves
        return MagicMock(move=self.move)

    def analyse(self, board, limit, multipv=None, root_moves=None):
        self.analyse_calls.append({"limit": limit, "multipv": multipv, "root_moves": root_moves})
        entries = self.analyses if self.analyses is not None else [(self.move.uci(), 25)]
        infos = []
        for uci, cp in entries[: max(1, multipv or 1)]:
            infos.append(
                {
                    "pv": [chess.Move.from_uci(uci)],
                    "score": chess.engine.PovScore(chess.engine.Cp(cp), board.turn),
                }
            )
        return infos

    def quit(self):
        self.closed = True


def make_choose_runner(engine, *, anti_draw=False, dynamic_think=False, contempt=False, think=0.05):
    """Runner built without __init__ (no real engine), enough for choose_move."""
    runner = object.__new__(UrkoChessRunner)
    runner.think_time = think
    runner.engine = engine
    runner.anti_draw = anti_draw
    runner.dynamic_think = dynamic_think
    runner.contempt = contempt
    runner._draw_avoided = 0
    runner._contempt_used = 0
    return runner


class ChessProtocolTests(unittest.TestCase):
    def test_default_engine_prefers_user_local_stockfish_18(self):
        expected = pathlib.Path.home() / ".local/bin/stockfish18"
        self.assertTrue(expected.exists())
        self.assertTrue(pathlib.Path(find_stockfish()).samefile(expected))

    def test_engine_configuration_only_uses_supported_uci_options(self):
        stockfish = FakeEngine(options={
            "Threads": object(), "Hash": object(), "Skill Level": object(),
            "UCI_LimitStrength": object(), "Ponder": object(),
        })
        self.assertEqual(
            configure_engine(stockfish, threads=2, hash_mb=128),
            {
                "Threads": 2, "Hash": 128, "Skill Level": 20,
                "UCI_LimitStrength": False,
            },
        )
        self.assertEqual(
            stockfish.configured,
            {
                "Threads": 2, "Hash": 128, "Skill Level": 20,
                "UCI_LimitStrength": False,
            },
        )

    def test_parser_accepts_stockfish_resource_options(self):
        args = build_parser().parse_args(["--threads", "2", "--hash-mb", "128"])
        self.assertEqual((args.threads, args.hash_mb), (2, 128))
        self.assertEqual(args.think_seconds, 1.0)

    def test_unwrap(self):
        self.assertEqual(unwrap({"status": "ok", "payload": {"gold": 1}}), {"gold": 1})
        with self.assertRaises(RuntimeError):
            unwrap({"status": "error", "payload": "bad"})

    def test_terminal_draw_error_is_classified_without_guessing_other_errors(self):
        self.assertEqual(terminal_result_from_error("this game already ended in a draw"), "draw")
        self.assertEqual(terminal_result_from_error("Game already ended: tablas"), "draw")
        self.assertIsNone(terminal_result_from_error("HTTP 503"))
        self.assertIsNone(terminal_result_from_error("request timed out"))

    def test_initial_state_to_fen(self):
        board = state_to_board(INITIAL_STATE)
        self.assertEqual(
            board.fen(),
            "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
        )

    def test_state_to_fen_en_passant(self):
        # Real position after 1. e4: white pawn on e4, black to move, ep target e3.
        cells = list(INITIAL_STATE["t"])
        cells[52] = "."  # e2
        cells[36] = "P"  # e4
        state = dict(INITIAL_STATE, t="".join(cells), ap=44, ply=1, turno="n")
        board = state_to_board(state)
        self.assertEqual(board.ep_square, chess.E3)
        self.assertEqual(board.turn, chess.BLACK)

    def test_server_allowlist_filters_invalid_moves(self):
        board = state_to_board(INITIAL_STATE)
        moves = server_legal_moves(board, ["e2e4", "e2e5", "garbage"])
        self.assertEqual([m.uci() for m in moves], ["e2e4"])

    def test_engine_is_restricted_to_server_moves(self):
        runner = make_choose_runner(FakeEngine("e2e4"))
        move = runner.choose_move(
            {"tablero": INITIAL_STATE, "legales": ["e2e4", "d2d4"]}
        )
        self.assertEqual(move, "e2e4")
        self.assertEqual(
            [m.uci() for m in runner.engine.root_moves], ["e2e4", "d2d4"]
        )

    def test_single_server_legal_move_skips_engine_search(self):
        engine = FakeEngine("e2e4")
        runner = make_choose_runner(engine, think=1.0)
        move = runner.choose_move({"tablero": INITIAL_STATE, "legales": ["e2e4"]})
        self.assertEqual(move, "e2e4")
        self.assertEqual(engine.play_calls, 0)
        self.assertEqual(engine.analyse_calls, [])

    def test_engine_move_outside_allowlist_is_rejected(self):
        runner = make_choose_runner(FakeEngine("g1f3"))
        with self.assertRaises(RuntimeError):
            runner.choose_move({"tablero": INITIAL_STATE, "legales": ["e2e4", "d2d4"]})

    def test_active_chess_game_filter(self):
        lobby = {
            "partidas": [
                {"partidaId": 1, "juego": "ajedrez"},
                {"partidaId": 2, "juego": "damas"},
                {"partidaId": 3, "game": "chess"},
            ]
        }
        self.assertEqual(
            [g["partidaId"] for g in UrkoChessRunner.active_chess_games(lobby)],
            [1, 3],
        )

    def test_gold_delta(self):
        result = ChessResult("1", "finished", "win", 10_000, 13_000, 12)
        self.assertEqual(result.gold_delta, 3_000)

    def test_server_result_is_normalized(self):
        state = {
            "miAsiento": 0,
            "jugadores": [
                {"asiento": 0, "resultado": "gano"},
                {"asiento": 1, "resultado": "perdio"},
            ],
        }
        self.assertEqual(UrkoChessRunner.result_name(state), "win")

    def test_game_meta_extracts_seat_opponent_type_and_motivo(self):
        state = {
            "miAsiento": 1,
            "jugadores": [
                {"asiento": 0, "esBot": True, "resultado": None},
                {"asiento": 1, "esBot": False, "resultado": None},
            ],
            "fin": {"motivo": "jaque mate"},
        }
        meta = UrkoChessRunner.game_meta(state)
        self.assertEqual(meta["seat"], 1)
        self.assertIs(meta["opponent_bot"], True)
        self.assertEqual(meta["motivo"], "jaque mate")

    def test_game_meta_without_fin_or_players(self):
        meta = UrkoChessRunner.game_meta({"miAsiento": 0})
        self.assertIsNone(meta["opponent_bot"])
        self.assertIsNone(meta["motivo"])


def board_to_state(board, rep=None):
    """Serialize a python-chess Board into a URKO tablero payload."""
    cells = ""
    for ch in board.board_fen().replace("/", ""):
        cells += "." * int(ch) if ch.isdigit() else ch
    ep = board.ep_square
    return {
        "v": 1,
        "g": "clasico",
        "t": cells,
        "turno": "b" if board.turn == chess.WHITE else "n",
        "enr": board.fen().split()[2].replace("-", ""),
        "ap": -1 if ep is None else (7 - chess.square_rank(ep)) * 8 + chess.square_file(ep),
        "sc": board.halfmove_clock,
        "rep": rep or {},
        "ply": board.ply(),
    }


def shuffled_knights_state(rep_count=2):
    """After 1.Nf3 Nf6 2.Ng1 Ng8 3.Nf3 Nf6 4.Ng1 Ng8 the board is back to the
    initial position with WHITE to move. The position-after-Nf3 key was already
    recorded ``rep_count`` times by the server; white playing Nf3 (g1f3) again
    brings it to rep_count+1 occurrences.

    rep_count=2 → the move itself completes the threefold (hard draw).
    rep_count=1 → the move reaches a second occurrence; the OPPONENT could
    then complete the threefold, so it is penalized too."""
    board = chess.Board()
    for uci in ["g1f3", "g8f6", "f3g1", "f6g8"] * 2:
        board.push_uci(uci)
    after_nf3 = board.copy()
    after_nf3.push_uci("g1f3")
    draw_key = urko_rep_key(after_nf3)
    state = {"tablero": board_to_state(board, rep={draw_key: rep_count})}
    return board, state, draw_key


class UrkoRepKeyTests(unittest.TestCase):
    def test_initial_position_key_matches_server_format(self):
        board = chess.Board()
        initial_t = "rnbqkbnr" + "pppppppp" + "." * 32 + "PPPPPPPP" + "RNBQKBNR"
        # Server: t + '|' + turno + '|' + enr + '|' + ap ; 'b' = white to move.
        self.assertEqual(urko_rep_key(board), f"{initial_t}|b|KQkq|-1")

    def test_key_after_nf3_matches_server_cells(self):
        _, _, draw_key = shuffled_knights_state()
        # Position after 1.Nf3: knight on f3, BLACK to move ('n' server-side).
        expected_t = (
            "rnbqkbnr" + "pppppppp" + "." * 24 + ".....N.."
            + "PPPPPPPP" + "RNBQKB.R"
        )
        self.assertEqual(draw_key, f"{expected_t}|n|KQkq|-1")

    def test_en_passant_target_uses_server_index(self):
        board = chess.Board()
        board.push_uci("e2e4")  # ep target e3 → server ap = 44 (a8=0 indexing)
        self.assertTrue(urko_rep_key(board).endswith("|44"))


class ServerDrawRuleTests(unittest.TestCase):
    def test_server_material_dead_replica(self):
        self.assertTrue(server_material_dead(chess.Board("4k3/8/8/8/8/8/8/4K3 w - - 0 1")))
        self.assertTrue(server_material_dead(chess.Board("4k3/8/8/8/8/8/8/4KN2 w - - 0 1")))
        self.assertTrue(server_material_dead(chess.Board("4k3/8/8/8/8/8/8/4KB2 w - - 0 1")))
        # Two minors: the server would keep playing (stricter than python-chess).
        self.assertFalse(server_material_dead(chess.Board("4k3/8/8/8/8/8/8/4KNN1 w - - 0 1")))
        self.assertFalse(server_material_dead(chess.Board("4k3/8/8/8/8/8/8/4KR2 w - - 0 1")))
        self.assertFalse(server_material_dead(chess.Board("4k3/8/8/8/8/8/8/4KP2 w - - 0 1")))

    def test_threefold_predicted_via_server_rep_dict(self):
        board, _, _ = shuffled_knights_state()
        _, state, _ = shuffled_knights_state()
        move = chess.Move.from_uci("g1f3")  # repeats a position twice already
        self.assertTrue(UrkoChessRunner._leads_to_server_draw(board, move, state["tablero"]["rep"]))
        self.assertFalse(UrkoChessRunner._leads_to_server_draw(board, move, {}))
        novel = chess.Move.from_uci("e2e4")
        self.assertFalse(UrkoChessRunner._leads_to_server_draw(board, novel, state["tablero"]["rep"]))

    def test_fifty_move_rule_at_100_halfmoves(self):
        board = chess.Board("4k3/8/8/8/8/8/8/4R3 w - - 99 50")
        move = chess.Move.from_uci("e1d1")
        self.assertTrue(UrkoChessRunner._leads_to_server_draw(board, move, {}))
        # A pawn move resets the counter.
        pawn_board = chess.Board("4k3/8/8/8/8/8/4P3/4K3 w - - 99 50")
        self.assertFalse(UrkoChessRunner._leads_to_server_draw(pawn_board, chess.Move.from_uci("e2e4"), {}))

    def test_mate_beats_every_draw_rule(self):
        # Scholar's-mate position: Qxf7# even though any counter could exist.
        board = chess.Board("r1bqkb1r/pppp1ppp/2n2n2/4p2Q/2B1P3/8/PPPP1PPP/RNB1K1NR w KQkq - 4 4")
        move = chess.Move.from_uci("h5f7")
        self.assertFalse(UrkoChessRunner._leads_to_server_draw(board, move, {}))

    def test_stalemate_counts_as_draw(self):
        board = chess.Board("7k/8/5KQ1/8/8/8/8/8 w - - 0 1")
        move = chess.Move.from_uci("g6f7")  # Qf7 stalemates the h8 king
        self.assertTrue(UrkoChessRunner._leads_to_server_draw(board, move, {}))

    def test_capture_to_bare_kings_is_dead_material_draw(self):
        board = chess.Board("4k3/8/8/8/8/8/4r3/4K3 w - - 0 1")
        move = chess.Move.from_uci("e1e2")  # Kxe2 → K vs K
        self.assertTrue(UrkoChessRunner._leads_to_server_draw(board, move, {}))


class AntiDrawChoiceTests(unittest.TestCase):
    def test_non_drawing_best_move_is_played_directly(self):
        engine = FakeEngine(analyses=[("e2e4", 25), ("d2d4", 20)])
        runner = make_choose_runner(engine, anti_draw=True)
        _, state, _ = shuffled_knights_state()
        state["legales"] = [m.uci() for m in state_to_board(state["tablero"]).legal_moves]
        move = runner.choose_move(state)
        self.assertEqual(move, "e2e4")
        self.assertEqual(len(engine.analyse_calls), 1)

    def test_drawing_best_move_is_swapped_for_alternative(self):
        engine = FakeEngine(analyses=[("g1f3", 10), ("e2e4", 8), ("d2d4", 5)])
        runner = make_choose_runner(engine, anti_draw=True)
        _, state, _ = shuffled_knights_state()
        state["legales"] = [m.uci() for m in state_to_board(state["tablero"]).legal_moves]
        move = runner.choose_move(state)
        self.assertEqual(move, "e2e4")  # 8 cp ≥ 10 − 60 tolerance
        self.assertEqual(runner._draw_avoided, 1)
        self.assertEqual(len(engine.analyse_calls), 2)  # primary + deep re-search

    def test_losing_position_keeps_the_drawing_move(self):
        engine = FakeEngine(analyses=[("g1f3", -300), ("e2e4", -500)])
        runner = make_choose_runner(engine, anti_draw=True)
        _, state, _ = shuffled_knights_state()
        state["legales"] = [m.uci() for m in state_to_board(state["tablero"]).legal_moves]
        move = runner.choose_move(state)
        self.assertEqual(move, "g1f3")  # draw is the best available result
        self.assertEqual(runner._draw_avoided, 0)

    def test_losing_position_prefers_highest_repetition_draw(self):
        # rep=2 means g1f3 completes the threefold directly (count 3) while a
        # first revisit elsewhere only reaches count 2 — pick the direct draw.
        engine = FakeEngine(analyses=[("a2a3", -260), ("g1f3", -300), ("e2e4", -500)])
        runner = make_choose_runner(engine, anti_draw=True)
        _, state, key = shuffled_knights_state()
        state["tablero"]["rep"]["other|n||-1"] = 1
        state["legales"] = [m.uci() for m in state_to_board(state["tablero"]).legal_moves]
        move = runner.choose_move(state)
        self.assertEqual(move, "g1f3")

    def test_second_occurrence_best_move_is_swapped_for_novel(self):
        # rep=1: best move only revisits (count 2), letting the opponent force
        # the threefold — the bot must prefer a fresh continuation instead.
        engine = FakeEngine(analyses=[("g1f3", 10), ("e2e4", 8), ("d2d4", 5)])
        runner = make_choose_runner(engine, anti_draw=True)
        _, state, _ = shuffled_knights_state(rep_count=1)
        state["legales"] = [m.uci() for m in state_to_board(state["tablero"]).legal_moves]
        move = runner.choose_move(state)
        self.assertEqual(move, "e2e4")
        self.assertEqual(runner._draw_avoided, 1)
        self.assertEqual(len(engine.analyse_calls), 2)

    def test_count2_move_kept_when_only_choice(self):
        engine = FakeEngine(analyses=[("g1f3", 10), ("h2h4", -400)])
        runner = make_choose_runner(engine, anti_draw=True)
        board, state, _ = shuffled_knights_state(rep_count=1)
        # Only g1f3 and h2h4 legal: g1f3 revisits (count 2), h2h4 is novel but
        # costs 410cp > 60cp tolerance → keep the revisit rather than blunder.
        state["legales"] = ["g1f3", "h2h4"]
        move = runner.choose_move(state)
        self.assertEqual(move, "g1f3")

    def test_escapes_certain_draw_paying_more_than_normal_tolerance(self):
        # Best move completes the threefold (rep_count=2 → count 3, a certain
        # draw). A playable alternative costs 210cp — past REP_CP_TOLERANCE (60)
        # but within REP_ESCAPE_CP_TOLERANCE (300). Since a draw banks 0 Gold,
        # the bot should pay the cost and keep playing instead of drawing.
        engine = FakeEngine(analyses=[("g1f3", 10), ("e2e4", -200), ("d2d4", -260)])
        runner = make_choose_runner(engine, anti_draw=True)
        _, state, _ = shuffled_knights_state(rep_count=2)
        state["legales"] = [m.uci() for m in state_to_board(state["tablero"]).legal_moves]
        move = runner.choose_move(state)
        self.assertEqual(move, "e2e4")  # escapes the draw despite -210cp cost
        self.assertEqual(runner._draw_avoided, 1)

    def test_never_dodges_a_draw_into_a_losing_position(self):
        # Same certain-draw best move, but the only non-drawing alternative is
        # clearly losing (-400cp, below -REP_BALANCED_CP). Escaping here would
        # trade a 0-Gold draw for a likely -bet loss, so the draw is kept.
        engine = FakeEngine(analyses=[("g1f3", 10), ("e2e4", -400)])
        runner = make_choose_runner(engine, anti_draw=True)
        _, state, _ = shuffled_knights_state(rep_count=2)
        state["legales"] = ["g1f3", "e2e4"]
        move = runner.choose_move(state)
        self.assertEqual(move, "g1f3")  # a draw beats walking into a loss
        self.assertEqual(runner._draw_avoided, 0)

    def test_normal_tolerance_still_applies_when_best_move_is_not_a_draw(self):
        # Best move is fresh (does NOT trigger a draw): the wide escape budget
        # must not apply. A 210cp-worse alternative stays rejected under the
        # normal 60cp tolerance.
        engine = FakeEngine(analyses=[("g1f3", 10), ("e2e4", -200)])
        runner = make_choose_runner(engine, anti_draw=True)
        # rep_count=1: g1f3 only revisits (count 2), not a certain draw, but the
        # opponent could complete it — still, escaping_draw is False here.
        _, state, _ = shuffled_knights_state(rep_count=1)
        state["legales"] = ["g1f3", "e2e4"]
        move = runner.choose_move(state)
        # count-2 g1f3 vs novel e2e4: e2e4 reduces the count (1<2) so it is the
        # improvement, but at -210cp it exceeds the normal 60cp tolerance → the
        # revisit is kept (unchanged legacy behavior for non-certain draws).
        self.assertEqual(move, "g1f3")

    def test_anti_draw_disabled_plays_engine_best(self):
        engine = FakeEngine(analyses=[("g1f3", 10)])
        runner = make_choose_runner(engine, anti_draw=False)
        _, state, _ = shuffled_knights_state()
        state["legales"] = [m.uci() for m in state_to_board(state["tablero"]).legal_moves]
        move = runner.choose_move(state)
        self.assertEqual(move, "g1f3")
        self.assertEqual(engine.analyse_calls, [])


class ClockSafetyTests(unittest.TestCase):
    def test_panic_clock_sends_first_legal_move_without_engine(self):
        engine = FakeEngine("e2e4")
        runner = make_choose_runner(engine, anti_draw=True)
        _, state, _ = shuffled_knights_state()
        state["msQueda"] = 900
        state["legales"] = ["g1f3", "e2e4"]
        move = runner.choose_move(state)
        self.assertEqual(move, "g1f3")
        self.assertEqual(engine.play_calls, 0)
        self.assertEqual(engine.analyse_calls, [])

    def test_think_budget_capped_by_remaining_clock(self):
        runner = make_choose_runner(FakeEngine(), think=6.0)
        board = chess.Board()
        self.assertAlmostEqual(runner.think_budget(board, 40, 4000), 1.5)  # 4s − 2.5s reserve
        self.assertAlmostEqual(runner.think_budget(board, 40, None), 6.0)

    def test_dynamic_think_scales_with_phase(self):
        runner = make_choose_runner(FakeEngine(), dynamic_think=True, think=6.0)
        middlegame = chess.Board()
        endgame = chess.Board("4k3/8/8/8/8/8/4P3/4K3 w - - 0 40")
        self.assertAlmostEqual(runner.think_budget(middlegame, 8, None), 1.5)   # opening
        self.assertAlmostEqual(runner.think_budget(middlegame, 40, None), 6.0)  # middlegame
        self.assertAlmostEqual(runner.think_budget(endgame, 40, None), 2.0)     # few pieces
        flat = make_choose_runner(FakeEngine(), dynamic_think=False, think=6.0)
        self.assertAlmostEqual(flat.think_budget(middlegame, 8, None), 6.0)

    def test_parser_exposes_opt_out_flags(self):
        args = build_parser().parse_args(["--no-anti-draw", "--no-dynamic-think", "--no-contempt"])
        self.assertTrue(args.no_anti_draw)
        self.assertTrue(args.no_dynamic_think)
        self.assertTrue(args.no_contempt)
        defaults = build_parser().parse_args([])
        self.assertFalse(defaults.no_anti_draw)
        self.assertFalse(defaults.no_dynamic_think)
        self.assertFalse(defaults.no_contempt)


MIDDLEGAME_MOVES = [
    "e2e4", "e7e5", "g1f3", "b8c6", "f1c4", "f8c5", "c2c3", "g8f6",
    "d2d3", "d7d6", "e1g1", "e8g8", "f1e1", "f8e8", "b1d2", "a7a6",
    "c4b3", "c5a7", "d2f1", "c8e6", "b3e6", "f7e6",
]  # 22 plies → past the opening-jitter window; white to move


def middlegame_state(rep=None):
    board = chess.Board()
    for uci in MIDDLEGAME_MOVES:
        board.push_uci(uci)
    state: dict = {"tablero": board_to_state(board, rep=rep or {})}
    state["legales"] = [m.uci() for m in board.legal_moves]
    return board, state


class ContemptTests(unittest.TestCase):
    def test_balanced_position_prefers_pawn_push_over_quiet_move(self):
        # e2e4-equivalent pawn push earns +8, quiet knight move does not.
        engine = FakeEngine(analyses=[("f3g5", 30), ("d3d4", 25)])
        runner = make_choose_runner(engine, anti_draw=True, contempt=True)
        _, state = middlegame_state()
        move = runner.choose_move(state)
        self.assertEqual(move, "d3d4")  # 25+8 = 33 > 30
        self.assertEqual(runner._contempt_used, 1)

    def test_balanced_position_penalizes_captures(self):
        # Nxe5 is the engine's top move but contempt dislikes trading in
        # balanced positions: 30-25=5 loses to d3d4 28+8=36.
        engine = FakeEngine(analyses=[("f3e5", 30), ("d3d4", 28)])
        runner = make_choose_runner(engine, anti_draw=True, contempt=True)
        _, state = middlegame_state()
        move = runner.choose_move(state)
        self.assertEqual(move, "d3d4")
        self.assertEqual(runner._contempt_used, 1)

    def test_winning_position_keeps_clean_best(self):
        engine = FakeEngine(analyses=[("f3g5", 300), ("d3d4", 290)])
        runner = make_choose_runner(engine, anti_draw=True, contempt=True)
        _, state = middlegame_state()
        move = runner.choose_move(state)
        self.assertEqual(move, "f3g5")  # cp > REP_BALANCED_CP → no contempt
        self.assertEqual(runner._contempt_used, 0)

    def test_contempt_never_plays_a_move_handing_the_opponent_repetition(self):
        engine = FakeEngine(analyses=[("f3g5", 30), ("d3d4", 25)])
        runner = make_choose_runner(engine, anti_draw=True, contempt=True)
        board = chess.Board()
        for uci in MIDDLEGAME_MOVES:
            board.push_uci(uci)
        after_d4 = board.copy()
        after_d4.push_uci("d3d4")
        state: dict = {"tablero": board_to_state(board, rep={urko_rep_key(after_d4): 2})}
        state["legales"] = [m.uci() for m in board.legal_moves]
        move = runner.choose_move(state)
        self.assertEqual(move, "f3g5")  # d3d4 filtered (rep count would reach 3 for opponent)

    def test_contempt_disabled_keeps_engine_best(self):
        engine = FakeEngine(analyses=[("f3g5", 30), ("d3d4", 25)])
        runner = make_choose_runner(engine, anti_draw=True, contempt=False)
        _, state = middlegame_state()
        move = runner.choose_move(state)
        self.assertEqual(move, "f3g5")
        self.assertEqual(runner._contempt_used, 0)

    def test_contempt_no_swap_when_best_is_already_top_adjusted(self):
        engine = FakeEngine(analyses=[("d3d4", 30), ("f3g5", 25)])
        runner = make_choose_runner(engine, anti_draw=True, contempt=True)
        _, state = middlegame_state()
        move = runner.choose_move(state)
        self.assertEqual(move, "d3d4")
        self.assertEqual(runner._contempt_used, 0)

    def test_opening_jitter_picks_from_near_equal_pool(self):
        import urko_chess
        engine = FakeEngine(analyses=[("g1f3", 25), ("e2e4", 24), ("d2d4", 23)])
        runner = make_choose_runner(engine, anti_draw=True, contempt=True)
        _, state, _ = shuffled_knights_state(rep_count=0)
        state["legales"] = [m.uci() for m in state_to_board(state["tablero"]).legal_moves]
        with patch.object(urko_chess.random, "choice", lambda seq: seq[-1]):
            move = runner.choose_move(state)
        self.assertEqual(move, "d2d4")  # forced last element of the jitter pool
        self.assertEqual(runner._contempt_used, 1)

    def test_opening_jitter_keeps_best_when_only_candidate(self):
        engine = FakeEngine(analyses=[("g1f3", 25)])
        runner = make_choose_runner(engine, anti_draw=True, contempt=True)
        _, state, _ = shuffled_knights_state(rep_count=0)
        state["legales"] = [m.uci() for m in state_to_board(state["tablero"]).legal_moves]
        move = runner.choose_move(state)
        self.assertEqual(move, "g1f3")
        self.assertEqual(runner._contempt_used, 0)


class GameHistoryTests(unittest.TestCase):
    def test_append_game_history_writes_jsonl_lines(self):
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "hist.jsonl"
            append_game_history("default", {"game_id": "1", "result": "win"}, path)
            append_game_history("default", {"game_id": "2", "result": "loss"}, path)
            lines = path.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 2)
            self.assertEqual(__import__("json").loads(lines[0])["game_id"], "1")

    def test_chess_history_path_is_isolated_per_account(self):
        self.assertNotEqual(
            chess_history_path("default"), chess_history_path("akun2")
        )


class FakeClient:
    def __init__(self, gold=10_000, active=None):
        self.gold = gold
        self.entered = []
        self.active = active or []

    def lobby(self):
        return {"gold": self.gold, "partidas": self.active}

    def enter_chess(self, bet):
        self.entered.append(bet)
        self.gold -= bet
        return {"partidaId": 99, "gold": self.gold}


class ChessGuardTests(unittest.TestCase):
    def make_runner(self, client):
        runner = object.__new__(UrkoChessRunner)
        runner.client = client
        runner.play_game = MagicMock(
            return_value=ChessResult("99", "finished", "draw", client.gold, client.gold, 0)
        )
        return runner

    def test_minimum_bet_guard(self):
        runner = self.make_runner(FakeClient())
        with self.assertRaises(ValueError):
            runner.run(games=1, bet=MIN_CHESS_BET - 1, reserve=0)

    def test_reserve_prevents_entry(self):
        client = FakeClient(gold=7_999)
        runner = self.make_runner(client)
        with tempfile.TemporaryDirectory() as directory:
            results = runner.run(
                games=1, bet=3_000, reserve=5_000,
                state_path=pathlib.Path(directory) / "state.json",
            )
        self.assertEqual(results, [])
        self.assertEqual(client.entered, [])

    def test_entry_when_reserve_is_preserved(self):
        client = FakeClient(gold=8_000)
        runner = self.make_runner(client)
        with tempfile.TemporaryDirectory() as directory:
            runner.run(
                games=1, bet=3_000, reserve=5_000,
                state_path=pathlib.Path(directory) / "state.json",
                history_path=pathlib.Path(directory) / "hist.jsonl",
            )
        self.assertEqual(client.entered, [3_000])

    def test_existing_chess_is_resumed_even_with_zero_new_games(self):
        client = FakeClient(
            gold=8_000,
            active=[{"partidaId": 7, "juego": "ajedrez"}],
        )
        runner = self.make_runner(client)
        with tempfile.TemporaryDirectory() as directory:
            runner.run(
                games=0,
                bet=3_000,
                reserve=8_000,
                account="default",
                lock_path=pathlib.Path(directory) / "chess.lock",
                state_path=pathlib.Path(directory) / "state.json",
                history_path=pathlib.Path(directory) / "hist.jsonl",
            )
        runner.play_game.assert_called_once()
        args, kwargs = runner.play_game.call_args
        self.assertEqual(args, (7, 8_000))
        self.assertTrue(callable(kwargs.get("on_matched")))
        self.assertEqual(client.entered, [])

    def test_terminal_draw_from_state_finishes_without_retrying_move_or_entry(self):
        client = FakeClient(gold=8_000)
        client.state = MagicMock(side_effect=RuntimeError("this game already ended in a draw"))
        runner = object.__new__(UrkoChessRunner)
        runner.client = client
        runner.game_timeout = 30
        runner.poll_seconds = 0.01
        result = runner.play_game(7, 8_000)
        self.assertEqual((result.status, result.result, result.gold_after), ("finished", "draw", 8_000))
        client.state.assert_called_once_with(7)
        self.assertEqual(client.entered, [])


class ChessQueueLockTests(unittest.TestCase):
    def test_second_account_waits_until_global_lock_is_released(self):
        with tempfile.TemporaryDirectory() as directory:
            lock_path = pathlib.Path(directory) / "chess.lock"
            first = acquire_chess_lock("default", lock_path=lock_path)
            acquired = []

            def wait_for_lock():
                acquired.append(acquire_chess_lock("akun2", lock_path=lock_path))

            waiter = threading.Thread(target=wait_for_lock)
            waiter.start()
            time.sleep(0.08)
            self.assertEqual(acquired, [])
            release_chess_lock(first)
            waiter.join(timeout=1)
            self.assertFalse(waiter.is_alive())
            self.assertEqual(len(acquired), 1)
            release_chess_lock(acquired[0])

    def test_waiting_account_can_stop_without_entering_chess(self):
        with tempfile.TemporaryDirectory() as directory:
            lock_path = pathlib.Path(directory) / "chess.lock"
            first = acquire_chess_lock("default", lock_path=lock_path)
            stopped = threading.Event()
            acquired = []
            waiter = threading.Thread(
                target=lambda: acquired.append(
                    acquire_chess_lock("akun2", stop_event=stopped, lock_path=lock_path)
                )
            )
            waiter.start()
            time.sleep(0.08)
            stopped.set()
            waiter.join(timeout=1)
            self.assertEqual(acquired, [None])
            release_chess_lock(first)

    def test_next_account_matchmakes_after_first_matches_before_first_game_finishes(self):
        with tempfile.TemporaryDirectory() as directory:
            lock_path = pathlib.Path(directory) / "chess.lock"
            client = FakeClient(gold=10_000)
            runner = object.__new__(UrkoChessRunner)
            runner.client = client
            first_searching = threading.Event()
            allow_match = threading.Event()
            first_finished = threading.Event()

            def play_game(game_id, gold_before, *, on_matched=None):
                first_searching.set()
                self.assertTrue(allow_match.wait(timeout=1))
                self.assertIsNotNone(on_matched)
                on_matched()
                self.assertTrue(first_finished.wait(timeout=1))
                return ChessResult(str(game_id), "finished", "draw", gold_before, gold_before, 0)

            runner.play_game = play_game
            run_thread = threading.Thread(
                target=lambda: runner.run(
                    games=1,
                    bet=3_000,
                    reserve=0,
                    account="default",
                    lock_path=lock_path,
                    state_path=pathlib.Path(directory) / "state.json",
                    history_path=pathlib.Path(directory) / "hist.jsonl",
                )
            )
            run_thread.start()
            self.assertTrue(first_searching.wait(timeout=1))

            second_lock = []
            waiter = threading.Thread(
                target=lambda: second_lock.append(
                    acquire_chess_lock("akun2", lock_path=lock_path)
                )
            )
            waiter.start()
            time.sleep(0.08)
            self.assertEqual(second_lock, [], "akun2 must wait while default is still searching")

            allow_match.set()
            waiter.join(timeout=1)
            self.assertEqual(len(second_lock), 1, "akun2 should start matchmaking once default matched")
            self.assertTrue(run_thread.is_alive(), "default game should still be playing in parallel")

            release_chess_lock(second_lock[0])
            first_finished.set()
            run_thread.join(timeout=1)
            self.assertFalse(run_thread.is_alive())


class ApiErrorClassificationTests(unittest.TestCase):
    def test_auth_is_never_transient(self):
        for status in (401, 403):
            error = APIError("auth ditolak", status_code=status)
            self.assertTrue(error.is_auth)
            self.assertFalse(error.is_transient)

    def test_non_json_body_is_transient_even_on_404(self):
        error = APIError("HTTP 404: non-JSON response", status_code=404, non_json=True)
        self.assertFalse(error.is_auth)
        self.assertTrue(error.is_transient)

    def test_server_error_is_transient(self):
        for status in (429, 500, 502, 503, 520):
            error = APIError(f"HTTP {status}", status_code=status)
            self.assertTrue(error.is_transient, f"{status} should be transient")

    def test_network_error_without_status_is_transient(self):
        error = APIError("Read timed out", status_code=None)
        self.assertTrue(error.is_transient)

    def test_json_client_error_is_not_transient(self):
        error = APIError("HTTP 400: bad request", status_code=400)
        self.assertFalse(error.is_transient)


class IllegalMoveDetectionTests(unittest.TestCase):
    def test_illegal_move_marker(self):
        for message in ("illegal move", "Invalid move", "movimiento ilegal", "movimiento no válido"):
            self.assertTrue(is_illegal_move_error(RuntimeError(message)), message)

    def test_unrelated_error_is_not_illegal_move(self):
        self.assertFalse(is_illegal_move_error(RuntimeError("HTTP 500: non-JSON response")))
        self.assertFalse(is_illegal_move_error(RuntimeError("table busy")))


class ChessBudgetLedgerTests(unittest.TestCase):
    def test_state_roundtrip_and_atomic_save(self):
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "state.json"
            state = {"version": 1, "games_claimed": 3, "games_completed": 2, "active_game_id": "77"}
            save_chess_state("default", state, path)
            loaded = load_chess_state("default", path)
            self.assertEqual(loaded["games_claimed"], 3)
            self.assertEqual(loaded["games_completed"], 2)
            self.assertEqual(loaded["active_game_id"], "77")

    def test_missing_state_yields_fresh_budget(self):
        with tempfile.TemporaryDirectory() as directory:
            loaded = load_chess_state("default", pathlib.Path(directory) / "nope.json")
            self.assertEqual(loaded["games_claimed"], 0)

    def test_manual_start_resets_budget(self):
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "state.json"
            save_chess_state("default", {"version": 1, "games_claimed": 5, "games_completed": 4, "active_game_id": None}, path)
            client = FakeClient(gold=8_000)
            runner = object.__new__(UrkoChessRunner)
            runner.client = client
            runner.play_game = MagicMock(
                return_value=ChessResult("99", "finished", "draw", 8_000, 8_000, 0)
            )
            runner.run(games=1, bet=3_000, reserve=0, reset_budget=True, state_path=path,
                       history_path=path.parent / "hist.jsonl")
            loaded = load_chess_state("default", path)
            self.assertEqual(loaded["games_claimed"], 1)

    def test_continue_budget_inherits_saved_ledger(self):
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "state.json"
            save_chess_state("default", {"version": 1, "games_claimed": 399, "games_completed": 398, "active_game_id": None}, path)
            client = FakeClient(gold=8_000)
            runner = object.__new__(UrkoChessRunner)
            runner.client = client
            runner.play_game = MagicMock(
                return_value=ChessResult("99", "finished", "draw", 8_000, 8_000, 0)
            )
            runner.run(games=400, bet=3_000, reserve=0, reset_budget=False, state_path=path,
                       history_path=path.parent / "hist.jsonl")
            loaded = load_chess_state("default", path)
            self.assertEqual(loaded["games_claimed"], 400)
            self.assertEqual(len(client.entered), 1)

    def test_continue_budget_at_cap_opens_no_new_games(self):
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "state.json"
            save_chess_state("default", {"version": 1, "games_claimed": 400, "games_completed": 400, "active_game_id": None}, path)
            client = FakeClient(gold=8_000)
            runner = object.__new__(UrkoChessRunner)
            runner.client = client
            runner.play_game = MagicMock()
            runner.run(games=400, bet=3_000, reserve=0, reset_budget=False, state_path=path,
                       history_path=path.parent / "hist.jsonl")
            self.assertEqual(client.entered, [], "budget cap must block new wagers")
            runner.play_game.assert_not_called()

    def test_chess_state_path_is_isolated_per_account(self):
        self.assertNotEqual(
            chess_state_path("default"), chess_state_path("akun2")
        )


if __name__ == "__main__":
    unittest.main()
