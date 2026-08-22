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


FARM = load_module("urko_farm_booster_test", "urko_farm.py")
MULTI = load_module("urko_multi_booster_test", "urko_multi.py")


def boost(boost_id, cost, level=1, currency="gold"):
    names = {
        "recharging": "Recharging speed",
        "energy": "Energy limit",
        "multiclick": "Multitap",
    }
    return {
        "id": boost_id,
        "name": names[boost_id],
        "level": level,
        "updateCost": cost,
        "updateCostCurrency": currency,
    }


class BoosterSelectionTests(unittest.TestCase):
    def setUp(self):
        self.boosters = [
            boost("multiclick", 100_000),
            boost("energy", 48_000),
            boost("recharging", 300_000),
        ]

    def test_recharging_wins_when_all_three_are_affordable(self):
        selected = FARM.choose_booster_upgrade(self.boosters, 500_000)
        self.assertEqual(selected["id"], "recharging")

    def test_energy_is_bought_when_recharging_is_not_affordable(self):
        selected = FARM.choose_booster_upgrade(self.boosters, 50_000)
        self.assertEqual(selected["id"], "energy")

    def test_multitap_is_bought_when_it_is_only_affordable_choice(self):
        choices = [
            boost("recharging", 300_000),
            boost("energy", 200_000),
            boost("multiclick", 100_000),
        ]
        selected = FARM.choose_booster_upgrade(choices, 120_000)
        self.assertEqual(selected["id"], "multiclick")

    def test_no_affordable_or_maxed_booster_returns_none(self):
        choices = [
            boost("recharging", -1),
            boost("energy", 48_000),
            boost("multiclick", 100_000),
        ]
        self.assertIsNone(FARM.choose_booster_upgrade(choices, 40_000))

    def test_list_order_does_not_change_hierarchy(self):
        selected = FARM.choose_booster_upgrade(list(reversed(self.boosters)), 500_000)
        self.assertEqual(selected["id"], "recharging")

    def test_non_gold_booster_is_not_selected(self):
        choices = [
            boost("recharging", 1, currency="rocket"),
            boost("energy", 48_000),
        ]
        selected = FARM.choose_booster_upgrade(choices, 50_000)
        self.assertEqual(selected["id"], "energy")


class BoosterPurchaseTests(unittest.TestCase):
    def client(self, gold=50_000):
        client = FARM.UrkoClient(
            "user=%7B%22id%22%3A999%7D&hash=verify",
            "booster-test",
            dry_run=False,
        )
        client.state = {
            "gold": gold,
            "usdt": 0,
            "energyLeft": 100,
            "dailyEnergy": 1000,
            "goldPerClick": 2,
            "rechargingEnergyPerSecond": 1,
            "level": "test",
        }
        return client

    def test_purchase_calls_live_endpoint_once_and_updates_state(self):
        client = self.client()
        calls = []

        def fake_post(path, body=None, *, mutating=False):
            calls.append((path, body or {}, mutating))
            if path == "/boosts/get":
                return [
                    boost("recharging", 300_000, level=3),
                    boost("energy", 48_000, level=5),
                    boost("multiclick", 100_000, level=3),
                ]
            if path == "/boosts/buy":
                return {"dailyEnergy": 1500}
            raise AssertionError(path)

        client.post = fake_post
        with contextlib.redirect_stdout(io.StringIO()) as output:
            result = client.upgrade_best_booster()
        self.assertEqual(result["id"], "energy")
        self.assertEqual(result["oldLevel"], 5)
        self.assertEqual(result["newLevel"], 6)
        self.assertEqual(calls, [
            ("/boosts/get", {}, False),
            ("/boosts/buy", {"boost": "energy"}, True),
        ])
        self.assertEqual(client.state["dailyEnergy"], 1500)
        self.assertEqual(client.state["gold"], 2000)
        self.assertIn("Energy limit Lv.5→6", output.getvalue())

    def test_no_affordable_booster_does_not_call_buy(self):
        client = self.client(gold=10_000)
        calls = []

        def fake_post(path, body=None, *, mutating=False):
            calls.append(path)
            return self_boosters

        self_boosters = [boost("recharging", 300_000), boost("energy", 48_000), boost("multiclick", 100_000)]
        client.post = fake_post
        with contextlib.redirect_stdout(io.StringIO()):
            result = client.upgrade_best_booster()
        self.assertIsNone(result)
        self.assertEqual(calls, ["/boosts/get"])

    def test_dry_run_never_calls_live_booster_endpoint(self):
        client = self.client()
        client.dry_run = True
        client.post = lambda *args, **kwargs: self.fail("post must not be called")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertIsNone(client.upgrade_best_booster())


class MultiAccountForwardingTests(unittest.TestCase):
    def test_no_auto_upgrade_is_forwarded_to_children(self):
        args = MULTI.parser().parse_args(["--no-auto-upgrade"])
        command = MULTI.child_command("default", args)
        self.assertIn("--no-auto-upgrade", command)


if __name__ == "__main__":
    unittest.main()
