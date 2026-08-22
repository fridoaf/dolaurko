import contextlib
import importlib.util
import io
import pathlib
import sys
import tempfile
import types
import unittest
import urllib.parse
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]


def load_module(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / filename)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


FARM = load_module("urko_farm_mint_test", "urko_farm.py")


def valid_init_data() -> str:
    return urllib.parse.urlencode({
        "query_id": "AAExample",
        "user": '{"id":6075693772}',
        "auth_date": "1786703090",
        "signature": "sig",
        "hash": "hash",
    })


def fake_get_initdata(mint_impl):
    module = types.ModuleType("get_initdata")
    module.mint_init_data = mint_impl
    return module


class MintConfigTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.patch_data = patch.object(FARM, "DATA_DIR", pathlib.Path(self.tmp.name) / "data")
        self.patch_data.start()
        self.addCleanup(self.patch_data.stop)

    def test_save_and_load_roundtrip(self):
        config = {"session": "s1", "bot": "MiningBuddiesBot", "app": "app", "start": None}
        FARM.save_mint_config("utama", config)
        self.assertEqual(FARM.load_mint_config("utama"), config)

    def test_missing_config_returns_none(self):
        self.assertIsNone(FARM.load_mint_config("ghost"))

    def test_invalid_json_returns_none(self):
        path = FARM.mint_config_path("utama")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{not json", encoding="utf-8")
        self.assertIsNone(FARM.load_mint_config("utama"))

    def test_missing_session_or_bot_returns_none(self):
        FARM.save_mint_config("utama", {"session": "s1"})  # no bot
        self.assertIsNone(FARM.load_mint_config("utama"))


class RefreshAuthTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.patch_data = patch.object(FARM, "DATA_DIR", pathlib.Path(self.tmp.name) / "data")
        self.patch_data.start()
        self.addCleanup(self.patch_data.stop)

    def client(self, account="utama"):
        return FARM.UrkoClient(valid_init_data(), account, dry_run=False)

    def test_no_config_returns_false_without_minting(self):
        mint = AsyncTrack()
        with patch.dict(sys.modules, {"get_initdata": fake_get_initdata(mint.mint)}), \
             contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(self.client().refresh_expired_auth())
        self.assertEqual(mint.calls, 0)

    def test_refresh_mints_saves_and_rekeys_client(self):
        mint = AsyncTrack(return_value=valid_init_data())
        FARM.save_mint_config("utama", {"session": "s1", "bot": "MiningBuddiesBot", "app": "app", "start": None})
        with patch.dict(sys.modules, {"get_initdata": fake_get_initdata(mint.mint)}), \
             contextlib.redirect_stdout(io.StringIO()):
            client = self.client()
            self.assertTrue(client.refresh_expired_auth())
        self.assertEqual(mint.calls, 1)
        # Credential was persisted to disk.
        self.assertTrue(FARM.cred_file("utama").exists())
        # Client instance was re-keyed with the fresh initData.
        self.assertEqual(client.init_data, valid_init_data())
        self.assertEqual(client.http.headers["launch-params"], valid_init_data())

    def test_refresh_is_throttled_within_60_seconds(self):
        mint = AsyncTrack(return_value=valid_init_data())
        FARM.save_mint_config("utama", {"session": "s1", "bot": "MiningBuddiesBot"})
        with patch.dict(sys.modules, {"get_initdata": fake_get_initdata(mint.mint)}), \
             contextlib.redirect_stdout(io.StringIO()):
            client = self.client()
            self.assertTrue(client.refresh_expired_auth())
            # A second attempt within the throttle window must not re-mint.
            self.assertFalse(client.refresh_expired_auth())
        self.assertEqual(mint.calls, 1)

    def test_mint_failure_returns_false(self):
        async def boom(**kwargs):
            raise RuntimeError("mtproto down")

        FARM.save_mint_config("utama", {"session": "s1", "bot": "MiningBuddiesBot"})
        with patch.dict(sys.modules, {"get_initdata": fake_get_initdata(boom)}), \
             contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(self.client().refresh_expired_auth())


class AsyncTrack:
    def __init__(self, return_value=None):
        self.calls = 0
        self.return_value = return_value

    async def mint(self, **kwargs):
        self.calls += 1
        return self.return_value


if __name__ == "__main__":
    unittest.main()