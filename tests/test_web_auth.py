import io
import json
import pathlib
import sys
import tempfile
import unittest
import urllib.parse
from contextlib import redirect_stdout
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import urko_auth


def valid_init_data() -> str:
    return urllib.parse.urlencode({
        "query_id": "AAExample",
        "user": json.dumps({"id": 123}),
        "auth_date": "1786703090",
        "signature": "sig",
        "hash": "hash",
    })


class WebAuthAdapterTests(unittest.TestCase):
    def test_save_reads_secret_from_stdin_and_never_prints_it(self):
        secret = valid_init_data()
        with tempfile.TemporaryDirectory(prefix="hermes-verify-urko-auth-") as temp:
            output = io.StringIO()
            target = pathlib.Path(temp) / "webtest"
            with patch.object(sys, "argv", ["urko_auth.py", "save", "--account", "webtest"]), patch.object(
                sys, "stdin", io.StringIO(secret)
            ), patch.object(urko_auth, "cred_file", return_value=target), patch.object(
                urko_auth, "save_credential"
            ) as save, redirect_stdout(output):
                self.assertEqual(urko_auth.entrypoint(), 0)
            save.assert_called_once_with("webtest", secret)
            self.assertNotIn(secret, output.getvalue())
            self.assertEqual(json.loads(output.getvalue()), {"ok": True, "account": "webtest"})

    def test_invalid_auth_error_does_not_echo_input(self):
        secret = "not-a-valid-secret"
        output = io.StringIO()
        with patch.object(sys, "argv", ["urko_auth.py", "save", "--account", "webtest"]), patch.object(
            sys, "stdin", io.StringIO(secret)
        ), redirect_stdout(output):
            self.assertEqual(urko_auth.entrypoint(), 2)
        self.assertNotIn(secret, output.getvalue())
        self.assertFalse(json.loads(output.getvalue())["ok"])

    def test_clear_removes_only_selected_account(self):
        with tempfile.TemporaryDirectory(prefix="hermes-verify-urko-auth-") as temp:
            target = pathlib.Path(temp) / "webtest"
            target.write_text("secret", encoding="utf-8")
            output = io.StringIO()
            with patch.object(sys, "argv", ["urko_auth.py", "clear", "--account", "webtest"]), patch.object(
                urko_auth, "cred_file", return_value=target
            ), redirect_stdout(output):
                self.assertEqual(urko_auth.entrypoint(), 0)
            self.assertFalse(target.exists())
            self.assertTrue(json.loads(output.getvalue())["removed"])


if __name__ == "__main__":
    unittest.main()
