import contextlib
import importlib.util
import io
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]


def load_module(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / filename)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


FARM = load_module("urko_farm_cooldown_test", "urko_farm.py")
MULTI = load_module("urko_multi_cooldown_test", "urko_multi.py")


class FakeStop:
    def __init__(self):
        self.waits = []

    def is_set(self):
        return False

    def wait(self, seconds):
        self.waits.append(seconds)
        return False


class InterruptingStop(FakeStop):
    def wait(self, seconds):
        self.waits.append(seconds)
        return True


class CooldownTests(unittest.TestCase):
    def test_seconds_until_full_uses_server_energy_and_recharge_rate(self):
        state = {
            "energyLeft": 1,
            "dailyEnergy": 2500,
            "rechargingEnergyPerSecond": 5,
        }
        self.assertEqual(FARM.seconds_until_energy_full(state), 500)
        state["energyLeft"] = 2500
        self.assertEqual(FARM.seconds_until_energy_full(state), 0)

    def test_unknown_or_zero_recharge_rate_returns_none(self):
        state = {"energyLeft": 10, "dailyEnergy": 1000, "rechargingEnergyPerSecond": 0}
        self.assertIsNone(FARM.seconds_until_energy_full(state))

    def test_dry_run_cooldown_waits_then_marks_energy_full(self):
        fake_stop = FakeStop()
        original_stop = FARM.STOP
        FARM.STOP = fake_stop
        try:
            client = FARM.UrkoClient(
                "user=%7B%22id%22%3A999%7D&hash=verify",
                "cooldown-test",
                dry_run=True,
            )
            client.state = {
                "gold": 0,
                "usdt": 0,
                "energyLeft": 100,
                "dailyEnergy": 1000,
                "goldPerClick": 2,
                "rechargingEnergyPerSecond": 10,
                "level": "test",
            }
            with contextlib.redirect_stdout(io.StringIO()) as output:
                full = client.cooldown_until_energy_full(fallback_poll=60)
            self.assertTrue(full)
            self.assertEqual(client.state["energyLeft"], 1000)
            self.assertEqual(fake_stop.waits, [])
            self.assertIn("COOLDOWN", output.getvalue())
            self.assertIn("ETA full=90s", output.getvalue())
        finally:
            FARM.STOP = original_stop

    def test_dashboard_parses_cooldown_and_full_eta(self):
        stats = MULTI.AccountStats("default", started_at=100.0)
        stats.ingest(
            "COOLDOWN | gold=10,000 | urko=100 | energy=100/2500 | "
            "gold/click=3 | level=bronze | recharge=5/s | ETA full=480s",
            now=200.0,
        )
        self.assertEqual(stats.status, "COOLDOWN")
        self.assertEqual(stats.cooldown_eta_seconds, 480)
        self.assertEqual(stats.eta_text, "full 8m")

    def test_live_cooldown_rechecks_server_until_authoritative_full(self):
        fake_stop = FakeStop()
        original_stop = FARM.STOP
        FARM.STOP = fake_stop
        try:
            client = FARM.UrkoClient(
                "user=%7B%22id%22%3A999%7D&hash=verify",
                "cooldown-live-test",
                dry_run=False,
            )
            client.state = {
                "gold": 0, "usdt": 0, "energyLeft": 0, "dailyEnergy": 100,
                "goldPerClick": 1, "rechargingEnergyPerSecond": 10, "level": "test",
            }
            server_states = iter([50, 100])

            def reconnect():
                client.state["energyLeft"] = next(server_states)
                return client.state

            client.reconnect_for_state = reconnect
            with contextlib.redirect_stdout(io.StringIO()):
                full = client.cooldown_until_energy_full(fallback_poll=60)
            self.assertTrue(full)
            self.assertEqual(client.state["energyLeft"], 100)
            self.assertEqual(fake_stop.waits, [12.0, 7.0])
        finally:
            FARM.STOP = original_stop

    def test_ctrl_c_interrupts_cooldown_before_reconnect(self):
        fake_stop = InterruptingStop()
        original_stop = FARM.STOP
        FARM.STOP = fake_stop
        try:
            client = FARM.UrkoClient(
                "user=%7B%22id%22%3A999%7D&hash=verify",
                "cooldown-interrupt-test",
                dry_run=False,
            )
            client.state = {
                "gold": 0, "usdt": 0, "energyLeft": 0, "dailyEnergy": 100,
                "goldPerClick": 1, "rechargingEnergyPerSecond": 10, "level": "test",
            }
            reconnects = []
            client.reconnect_for_state = lambda: reconnects.append(True)
            with contextlib.redirect_stdout(io.StringIO()):
                full = client.cooldown_until_energy_full(fallback_poll=60)
            self.assertFalse(full)
            self.assertEqual(reconnects, [])
            self.assertEqual(fake_stop.waits, [12.0])
        finally:
            FARM.STOP = original_stop


if __name__ == "__main__":
    unittest.main()
