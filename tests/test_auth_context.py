import importlib.util
import io
import pathlib
import sys
import unittest
import urllib.parse
from contextlib import redirect_stderr
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("urko_farm_auth_test", ROOT / "urko_farm.py")
assert SPEC is not None and SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)


class AuthContextTests(unittest.TestCase):
    def test_supergroup_without_query_id_is_rejected_early(self):
        init_data = urllib.parse.urlencode({
            "user": '{"id":6075693772}',
            "chat_instance": "-2102799166653838106",
            "chat_type": "supergroup",
            "auth_date": "1786703090",
            "signature": "sig",
            "hash": "hash",
        })
        with self.assertRaisesRegex(ValueError, "DM bot"):
            MODULE.validate_game_auth_context(init_data)

    def test_dm_query_id_context_is_accepted(self):
        init_data = urllib.parse.urlencode({
            "query_id": "AAExample",
            "user": '{"id":6075693772}',
            "auth_date": "1786703090",
            "signature": "sig",
            "hash": "hash",
        })
        MODULE.validate_game_auth_context(init_data)

    def test_entrypoint_prints_clean_validation_error_without_traceback(self):
        stderr = io.StringIO()
        with patch.object(MODULE, "main", side_effect=ValueError("Buka URKO dari DM bot")), redirect_stderr(stderr):
            result = MODULE.entrypoint()
        self.assertEqual(result, 2)
        self.assertEqual(stderr.getvalue(), "Error: Buka URKO dari DM bot\n")
        self.assertNotIn("Traceback", stderr.getvalue())

    def test_import_auth_reads_hidden_prompt_and_saves_without_argv(self):
        init_data = urllib.parse.urlencode({
            "query_id": "AAExample",
            "user": '{"id":6075693772}',
            "auth_date": "1786703090",
            "signature": "sig",
            "hash": "hash",
        })
        url = "https://tap.urko.io/#" + urllib.parse.urlencode({"tgWebAppData": init_data})
        args = MODULE.build_parser().parse_args(["--import-auth", "--account", "hidden-test"])
        with patch("getpass.getpass", return_value=url), patch.object(MODULE, "save_credential") as save:
            loaded = MODULE.load_credential(args)
        self.assertEqual(loaded, init_data)
        save.assert_called_once_with("hidden-test", init_data)


if __name__ == "__main__":
    unittest.main()
