import pathlib
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import urko_status


class StatusAdapterTests(unittest.TestCase):
    def test_public_state_only_contains_safe_fields(self):
        state = {
            "gold": "12345.9",
            "usdt": "2.5",
            "energyLeft": 800,
            "dailyEnergy": 3000,
            "goldPerClick": 3,
            "level": "bronze",
            "rechargingEnergyPerSecond": 2,
            "launchParams": "must-not-leak",
            "hash": "must-not-leak",
        }
        result = urko_status.public_state("akun2", state, 42)
        self.assertEqual(result["gold"], 12345)
        self.assertEqual(result["urko"], 2.5)
        self.assertEqual(result["latencyMs"], 42)
        self.assertNotIn("launchParams", result)
        self.assertNotIn("hash", result)

    def test_saved_accounts_ignores_locks_and_state_files(self):
        with tempfile.TemporaryDirectory(prefix="hermes-verify-urko-status-") as temp:
            root = pathlib.Path(temp)
            for name in ("default", "akun2", ".default.lock", "state_cache", "README.md"):
                (root / name).touch()
            with patch.object(urko_status, "DATA_DIR", root):
                self.assertEqual(urko_status.saved_accounts(), ["akun2", "default"])

    def test_missing_account_never_reads_credentials(self):
        with patch.object(pathlib.Path, "is_file", return_value=False):
            result = urko_status.read_account("missing")
        self.assertEqual(result["status"], "missing")
        self.assertNotIn("credential", result)


if __name__ == "__main__":
    unittest.main()
