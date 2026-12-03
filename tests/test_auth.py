from __future__ import annotations

import json
import time
import unittest

from xredeem.auth import EpicAuth, EpicSession, XboxAuth
from xredeem.errors import AuthError, HttpError

from tests.helpers import FakeTransport, json_response


def http_error(status: int, payload: dict) -> HttpError:
    return HttpError(
        status, "POST", "https://example.invalid", json.dumps(payload).encode()
    )


class EpicAuthTests(unittest.TestCase):
    def test_external_login_form(self) -> None:
        transport = FakeTransport(
            [
                json_response(
                    {
                        "access_token": "at",
                        "refresh_token": "rt",
                        "expires_in": 3600,
                        "account_id": "acc",
                        "displayName": "Name",
                        "token_type": "bearer",
                    }
                )
            ]
        )
        session = EpicAuth(transport).external_login(
            "xsts", external_auth_type="xbl", client="fortnite_ios"
        )
        call = transport.calls[0]
        self.assertEqual(call.form["grant_type"], "external_auth")
        self.assertEqual(call.form["external_auth_type"], "xbl")
        self.assertEqual(call.form["external_auth_token"], "xsts")
        self.assertEqual(call.basic_auth[0], "3446cd72694c4a4485d81b77adbb2141")
        self.assertEqual(session.account_id, "acc")
        self.assertTrue(session.expires_in > 3000)

    def test_refresh_keeps_old_refresh_token_when_omitted(self) -> None:
        transport = FakeTransport(
            [
                json_response(
                    {
                        "access_token": "new",
                        "expires_in": 3600,
                        "account_id": "acc",
                        "expires_at": "2030-01-01T00:00:00.000Z",
                    }
                )
            ]
        )
        session = EpicSession("acc", "Name", "old", "keep-me", int(time.time()) + 10)
        refreshed = EpicAuth(transport).refresh(session)
        self.assertEqual(refreshed.access_token, "new")
        self.assertEqual(refreshed.refresh_token, "keep-me")
        self.assertGreater(refreshed.expires_at, int(time.time()))

    def test_platform_token_url_and_token_extraction(self) -> None:
        transport = FakeTransport([json_response({"token": "platform-token"})])
        session = EpicSession(
            "acc", "Name", "access", "refresh", int(time.time()) + 3600, "client-id"
        )
        token = EpicAuth(transport).platform_token(session)
        self.assertEqual(token, "platform-token")
        self.assertIn(
            "/account/api/public/account/acc/platformToken/xbl/client-id",
            transport.calls[0].url,
        )
        self.assertIsNone(transport.calls[0].json_body)

    def test_platform_token_sends_exchange_code(self) -> None:
        transport = FakeTransport([json_response({"accessToken": "platform-token"})])
        session = EpicSession(
            "acc", "Name", "access", "refresh", int(time.time()) + 3600, "client-id"
        )
        token = EpicAuth(transport).platform_token(session, exchange_code="ms-code")
        self.assertEqual(token, "platform-token")
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(transport.calls[0].json_body, {"exchangeCode": "ms-code"})

    def test_platform_token_401_is_not_retried(self) -> None:
        transport = FakeTransport([http_error(401, {"error": "unauthorized"})])
        session = EpicSession(
            "acc", "Name", "access", "refresh", int(time.time()) + 3600, "client-id"
        )
        with self.assertRaises(AuthError):
            EpicAuth(transport).platform_token(session, exchange_code="ms-code")
        self.assertEqual(len(transport.calls), 1)

    def test_external_login_captures_auth_tokens(self) -> None:
        transport = FakeTransport(
            [
                json_response(
                    {
                        "access_token": "at",
                        "refresh_token": "rt",
                        "expires_in": 3600,
                        "account_id": "acc",
                        "authTokens": ["platform-1", "platform-2"],
                    }
                )
            ]
        )
        session = EpicAuth(transport).external_login(
            "XBL3.0 x=uhs;token", external_auth_type="xbl_xtoken", client="fortnite_xsx"
        )
        self.assertEqual(session.auth_tokens, ["platform-1", "platform-2"])

    def test_xbl_header_token_format(self) -> None:
        from xredeem.auth import XblTokens

        tokens = XblTokens("xsts", "uhs-1")
        self.assertEqual(tokens.header_token, "XBL3.0 x=uhs-1;xsts")


class XboxAuthTests(unittest.TestCase):
    def test_device_poll_handles_authorization_pending(self) -> None:
        transport = FakeTransport(
            [
                http_error(400, {"error": "authorization_pending"}),
                json_response(
                    {"access_token": "ms", "refresh_token": "msr", "expires_in": 3600}
                ),
            ]
        )
        tokens = XboxAuth(transport).poll_device_code(
            "device", interval=1, expires_in=30, sleep=lambda _: None
        )
        self.assertEqual(tokens.access_token, "ms")
        self.assertEqual(tokens.refresh_token, "msr")

    def test_xsts_extracts_claims(self) -> None:
        transport = FakeTransport(
            [
                json_response(
                    {
                        "Token": "xsts-token",
                        "NotAfter": "2030-01-01T00:00:00.0000000Z",
                        "DisplayClaims": {"xui": [{"uhs": "uhs-1", "gtg": "Gamertag"}]},
                    }
                )
            ]
        )
        tokens = XboxAuth(transport).xsts("user-token")
        self.assertEqual(tokens.xsts_token, "xsts-token")
        self.assertEqual(tokens.user_hash, "uhs-1")
        self.assertEqual(tokens.gamertag, "Gamertag")
        self.assertGreater(tokens.expires_at, int(time.time()))

    def test_xsts_error_is_mapped_to_actionable_message(self) -> None:
        transport = FakeTransport(
            [http_error(401, {"XErr": 2148916233, "Message": "no account"})]
        )
        with self.assertRaises(AuthError) as context:
            XboxAuth(transport).xsts("user-token")
        self.assertIn("no Xbox profile", str(context.exception))

    def test_user_token_uses_d_prefix(self) -> None:
        transport = FakeTransport([json_response({"Token": "user-token"})])
        XboxAuth(transport).user_token("ms-access")
        props = transport.calls[0].json_body["Properties"]
        self.assertEqual(props["RpsTicket"], "d=ms-access")
        self.assertEqual(props["AuthMethod"], "RPS")
        self.assertEqual(
            transport.calls[0].headers.get("x-xbl-contract-version"), "1"
        )

    def test_legacy_device_code_start(self) -> None:
        transport = FakeTransport(
            [
                json_response(
                    {
                        "device_code": "dev",
                        "user_code": "CODE",
                        "verification_uri": "https://www.microsoft.com/link",
                        "interval": 5,
                        "expires_in": 900,
                    }
                )
            ]
        )
        auth = XboxAuth(transport, flow="legacy")
        data = auth.start_device_code()
        self.assertEqual(data["user_code"], "CODE")
        call = transport.calls[0]
        self.assertEqual(call.url, "https://login.live.com/oauth20_connect.srf")
        self.assertEqual(call.form["response_type"], "device_code")
        self.assertEqual(call.form["client_id"], "000000004C12AE6F")
        self.assertIn("MBI_SSL", call.form["scope"])

    def test_legacy_poll_uses_live_token_endpoint(self) -> None:
        transport = FakeTransport(
            [
                http_error(400, {"error": "authorization_pending"}),
                json_response(
                    {"access_token": "ms", "refresh_token": "msr", "expires_in": 3600}
                ),
            ]
        )
        auth = XboxAuth(transport, flow="legacy")
        tokens = auth.poll_device_code(
            "device", interval=1, expires_in=30, sleep=lambda _: None
        )
        self.assertEqual(tokens.access_token, "ms")
        self.assertEqual(
            transport.calls[1].url, "https://login.live.com/oauth20_token.srf"
        )

    def test_legacy_user_token_has_no_d_prefix(self) -> None:
        transport = FakeTransport([json_response({"Token": "user-token"})])
        XboxAuth(transport, flow="legacy").user_token("mbi-ssl-ticket")
        props = transport.calls[0].json_body["Properties"]
        self.assertEqual(props["RpsTicket"], "mbi-ssl-ticket")
        self.assertEqual(props["AuthMethod"], "RPS")

    def test_legacy_refresh_uses_live_connect(self) -> None:
        transport = FakeTransport(
            [
                json_response(
                    {"access_token": "ms", "expires_in": 3600}
                )
            ]
        )
        tokens = XboxAuth(transport, flow="legacy").refresh("old-refresh")
        call = transport.calls[0]
        self.assertEqual(call.url, "https://login.live.com/oauth20_token.srf")
        self.assertEqual(call.form["grant_type"], "refresh_token")
        self.assertIn("MBI_SSL", call.form["scope"])
        self.assertEqual(tokens.refresh_token, "old-refresh")


if __name__ == "__main__":
    unittest.main()
