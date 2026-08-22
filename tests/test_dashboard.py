import importlib.util
import pathlib
import sys
import unittest

from rich.console import Console

ROOT = pathlib.Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("urko_multi_test", ROOT / "urko_multi.py")
assert SPEC is not None
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)


class DashboardParsingTests(unittest.TestCase):
    def test_tap_line_updates_account_and_estimates_growth(self):
        stats = MODULE.AccountStats("akun2", started_at=100.0)
        stats.ingest(
            "[2026-08-14 09:05:00] Initial state | gold=30,000 | urko=0 | "
            "energy=1000/3000 | gold/click=3 | level=wood",
            now=100.0,
        )
        stats.ingest(
            "[2026-08-14 09:06:00] Tap +20 (session 100) | gold=30,300 | urko=0 | "
            "energy=700/3000 | gold/click=3 | level=wood",
            now=160.0,
        )
        self.assertEqual(stats.gold, 30300)
        self.assertEqual(stats.gold_gain, 300)
        self.assertEqual(stats.session_taps, 100)
        self.assertAlmostEqual(stats.gold_per_hour, 18000)
        self.assertAlmostEqual(stats.urko_equivalent_per_hour, 36)
        self.assertAlmostEqual(stats.taps_per_minute, 100)
        self.assertAlmostEqual(stats.energy_eta_minutes, 700 / (100 * 3))
        self.assertEqual(stats.status, "TAPPING")

    def test_waiting_and_finished_status_are_detected(self):
        stats = MODULE.AccountStats("default", started_at=100.0)
        stats.ingest("[2026-08-14 09:00:00] Menunggu regenerasi/state 67s", now=101.0)
        self.assertEqual(stats.status, "WAITING")
        stats.ingest("[2026-08-14 09:01:07] Selesai | taps=20 | gold=20", now=168.0)
        self.assertEqual(stats.status, "DONE")

    def test_renderable_contains_growth_and_estimation_columns(self):
        states = {"default": MODULE.AccountStats("default", started_at=100.0)}
        states["default"].ingest(
            "[2026-08-14 09:00:00] Initial state | gold=10,000 | urko=100 | "
            "energy=500/2500 | gold/click=3 | level=bronze",
            now=100.0,
        )
        states["default"].ingest(
            "[2026-08-14 09:01:00] Tap +10 (session 100) | gold=10,300 | urko=100 | "
            "energy=200/2500 | gold/click=3 | level=bronze",
            now=160.0,
        )
        renderable = MODULE.build_dashboard(states, ["default mulai tapping"], speed_multiplier=3.0)
        console = Console(record=True, width=180, color_system=None)
        console.print(renderable)
        text = console.export_text()
        self.assertIn("TOTAL Δ GOLD", text)
        self.assertIn("EST. GOLD/JAM", text)
        self.assertIn("URKO/jam", text)

    def test_bonus_gold_does_not_inflate_tap_rate_estimate(self):
        stats = MODULE.AccountStats("default", started_at=100.0)
        stats.ingest(
            "Initial state | gold=10,000 | urko=0 | energy=1000/3000 | "
            "gold/click=3 | level=bronze",
            now=100.0,
        )
        # Includes a 10,000 Gold dust bonus, but only 100 taps × 3 Gold were farmed.
        stats.ingest(
            "Tap +10 (session 100) | gold=20,300 | urko=0 | energy=700/3000 | "
            "gold/click=3 | level=bronze",
            now=160.0,
        )
        self.assertEqual(stats.gold_gain, 10300)
        self.assertAlmostEqual(stats.gold_per_hour, 18000)

    def test_dashboard_keeps_estimates_readable_at_eighty_columns(self):
        states = {
            "default": MODULE.AccountStats("default", started_at=100.0),
            "akun2": MODULE.AccountStats("akun2", started_at=100.0),
        }
        for index, stats in enumerate(states.values()):
            stats.ingest(
                f"Initial state | gold={10_000 + index * 5_000:,} | urko={index * 100} | "
                "energy=2000/3000 | gold/click=3 | level=bronze",
                now=100.0,
            )
            stats.ingest(
                f"Tap +10 (session 100) | gold={10_300 + index * 5_000:,} | urko={index * 100} | "
                "energy=1700/3000 | gold/click=3 | level=bronze",
                now=160.0,
            )
        console = Console(record=True, width=80, color_system=None)
        console.print(MODULE.build_dashboard(states, [], speed_multiplier=3.0))
        text = console.export_text()
        self.assertIn("default", text)
        self.assertIn("akun2", text)
        self.assertIn("Gold/jam", text)
        self.assertIn("URKO/jam", text)
        self.assertIn("Tap/mnt", text)


if __name__ == "__main__":
    unittest.main()
