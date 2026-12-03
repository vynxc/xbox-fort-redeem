from __future__ import annotations

import io
import json
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from xredeem.cli import _start_xbox_device, extract_exchange_code, main
from xredeem.errors import HttpError
from xredeem.store import SessionStore

from tests.helpers import FakeTransport, json_response


def make_session(path: Path) -> None:
    now = int(time.time())
    SessionStore(path).save(
        {
            "epic": {
                "account_id": "account-1",
                "display_name": "Tester",
                "access_token": "epic-access",
                "refresh_token": "epic-refresh",
                "expires_at": now + 3600,
                "client": "client-id",
            },
            "xbox": {
                "ms_refresh_token": "ms-refresh",
                "xsts_token": "xsts-token",
                "xsts_expires_at": now + 3600,
                "user_hash": "uhs",
                "gamertag": "Gamertag",
            },
        }
    )


class CliTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "session.json"
        make_session(self.path)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def run_cli(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with patch("xredeem.cli.Transport", lambda **_: FakeTransport()):
            with redirect_stdout(out), redirect_stderr(err):
                code = main(["--session", str(self.path), *argv])
        return code, out.getvalue(), err.getvalue()

    def test_dry_run_uses_stored_xsts_token(self) -> None:
        code, out, _ = self.run_cli(
            "redeem", "--no-platform-token", "--dry-run", "--yes"
        )
        self.assertEqual(code, 0)
        self.assertIn("MicrosoftStore", out)
        self.assertIn("Dry run: nothing was sent.", out)
        self.assertIn('"authTokens"', out)
        self.assertIn("XBL3.0...oken", out)  # masked, not raw
        self.assertNotIn("xsts-token\"", out)

    def test_param_cannot_override_protected_field(self) -> None:
        code, _, err = self.run_cli(
            "redeem",
            "--no-platform-token",
            "--dry-run",
            "--yes",
            "--param",
            "appStore=EpicPurchasingService",
        )
        self.assertEqual(code, 2)
        self.assertIn("Refused", err)

    def test_status_without_session(self) -> None:
        missing = Path(self.tmp.name) / "missing.json"
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            code = main(["--session", str(missing), "status"])
        self.assertEqual(code, 1)
        self.assertIn("No session", out.getvalue())

    def test_status_reports_account(self) -> None:
        code, out, _ = self.run_cli("status")
        self.assertEqual(code, 0)
        self.assertIn("Tester", out)
        self.assertIn("Gamertag", out)


class ExchangeCodeTests(unittest.TestCase):
    def test_bare_code(self) -> None:
        self.assertEqual(extract_exchange_code("M.R3_BAY.abc"), "M.R3_BAY.abc")

    def test_full_redirect_url(self) -> None:
        url = "https://www.epicgames.com/id/oauth-authorized?code=M.R3_BAY.abc%2Bdef&x=1"
        self.assertEqual(extract_exchange_code(url), "M.R3_BAY.abc+def")

    def test_quoted_value(self) -> None:
        self.assertEqual(extract_exchange_code('"M.R3_BAY.abc"'), "M.R3_BAY.abc")

    def test_none(self) -> None:
        self.assertIsNone(extract_exchange_code(None))


class XboxStartTests(unittest.TestCase):
    def test_auto_falls_back_to_legacy_when_v2_rejects_client(self) -> None:
        rejected = HttpError(
            400,
            "POST",
            "https://login.microsoftonline.com/consumers/oauth2/v2.0/devicecode",
            json.dumps({"error": "unauthorized_client"}).encode(),
        )
        transport = FakeTransport(
            [
                rejected,
                json_response(
                    {
                        "device_code": "dev",
                        "user_code": "CODE",
                        "verification_uri": "https://www.microsoft.com/link",
                        "interval": 5,
                        "expires_in": 900,
                    }
                ),
            ]
        )
        ctx = SimpleNamespace(http=transport)
        args = SimpleNamespace(flow="auto", ms_client_id=None)
        auth, start = _start_xbox_device(ctx, args)

        self.assertEqual(auth.flow, "legacy")
        self.assertEqual(start["user_code"], "CODE")
        self.assertIn("login.microsoftonline.com", transport.calls[0].url)
        self.assertEqual(
            transport.calls[1].url, "https://login.live.com/oauth20_connect.srf"
        )


if __name__ == "__main__":
    unittest.main()
