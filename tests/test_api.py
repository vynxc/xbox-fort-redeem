from __future__ import annotations

import unittest

from xredeem.api import (
    EpicApi,
    RedeemRequest,
    filter_items,
    profile_items,
    summarize,
)
from xredeem.errors import SafetyError

from tests.helpers import FakeTransport, json_response


class RedeemRequestTests(unittest.TestCase):
    def test_payload_matches_captured_shape(self) -> None:
        request = RedeemRequest(
            app_store="XboxLiveStore",
            auth_tokens=["token"],
            receipt_ids=["r1"],
        )
        payload = request.to_payload()
        self.assertEqual(
            list(payload),
            [
                "appStore",
                "authTokens",
                "receiptIds",
                "refreshType",
                "verifierModeOverride",
                "purchaseCorrelationId",
            ],
        )
        self.assertEqual(payload["appStore"], "XboxLiveStore")
        self.assertEqual(payload["refreshType"], "ForceAll")
        self.assertEqual(payload["verifierModeOverride"], "DefaultToConfig")

    def test_verifier_bypass_is_refused(self) -> None:
        request = RedeemRequest(auth_tokens=["t"], verifier_mode_override="Bypass")
        with self.assertRaises(SafetyError):
            request.validate()

    def test_unknown_refresh_type_is_refused(self) -> None:
        request = RedeemRequest(auth_tokens=["t"], refresh_type="Everything")
        with self.assertRaises(SafetyError):
            request.validate()

    def test_empty_auth_tokens_are_refused(self) -> None:
        with self.assertRaises(SafetyError):
            RedeemRequest(auth_tokens=[]).validate()

    def test_blank_tokens_are_refused(self) -> None:
        with self.assertRaises(SafetyError):
            RedeemRequest(auth_tokens=["   "]).validate()

    def test_extra_cannot_override_protected_fields(self) -> None:
        request = RedeemRequest(
            auth_tokens=["t"], extra={"verifierModeOverride": "Bypass"}
        )
        with self.assertRaises(SafetyError):
            request.validate()

    def test_receipt_ids_are_trimmed(self) -> None:
        request = RedeemRequest(auth_tokens=[" t "], receipt_ids=[" r1 "])
        request.validate()
        self.assertEqual(request.auth_tokens, ["t"])
        self.assertEqual(request.receipt_ids, ["r1"])


class EpicApiTests(unittest.TestCase):
    def test_redeem_url_headers_and_body(self) -> None:
        transport = FakeTransport([json_response({"success": True})])
        api = EpicApi("access", "account", transport)
        request = RedeemRequest(
            app_store="XboxLiveStore", auth_tokens=["platform"], receipt_ids=["r1"]
        )
        result = api.redeem_real_money_purchases(request)

        self.assertTrue(result.ok)
        call = transport.calls[0]
        self.assertEqual(call.method, "POST")
        self.assertIn(
            "/fortnite/api/game/v2/profile/account/client/RedeemRealMoneyPurchases",
            call.url,
        )
        self.assertIn("profileId=common_core", call.url)
        self.assertIn("rvn=-1", call.url)
        self.assertEqual(call.headers["Authorization"], "bearer access")
        self.assertEqual(call.json_body["appStore"], "XboxLiveStore")
        self.assertEqual(call.json_body["authTokens"], ["platform"])

    def test_profile_override(self) -> None:
        transport = FakeTransport([json_response({"success": True})])
        api = EpicApi("access", "account", transport)
        api.redeem_real_money_purchases(
            RedeemRequest(auth_tokens=["t"]), profile_id="athena"
        )
        self.assertIn("profileId=athena", transport.calls[0].url)

    def test_error_code_marks_result_not_ok(self) -> None:
        transport = FakeTransport(
            [json_response({"errorCode": "errors.com.epicgames.validation.failed"})]
        )
        api = EpicApi("access", "account", transport)
        result = api.redeem_real_money_purchases(RedeemRequest(auth_tokens=["t"]))
        self.assertFalse(result.ok)

    def test_query_profile_extracts_items(self) -> None:
        payload = {
            "profileChanges": [
                {"profile": {"items": {"a": {"templateId": "AthenaCharacter:CID_1"}}}}
            ]
        }
        transport = FakeTransport([json_response(payload)])
        api = EpicApi("access", "account", transport)
        data = api.query_profile("athena")
        self.assertEqual(len(profile_items(data)), 1)
        self.assertIn("QueryProfile", transport.calls[0].url)
        self.assertEqual(transport.calls[0].method, "POST")

    def test_summarize_surfaces_common_fields(self) -> None:
        lines = summarize(
            {
                "success": True,
                "itemsGranted": ["a"],
                "profileChanges": [{"profile": {"items": {"a": {}, "b": {}}}}],
                "notifications": [{"message": "Granted"}],
            }
        )
        joined = "\n".join(lines)
        self.assertIn("success: True", joined)
        self.assertIn("itemsGranted", joined)
        self.assertIn("profile items after call: 2", joined)
        self.assertIn("Granted", joined)

    def test_summarize_lists_granted_loot(self) -> None:
        lines = summarize(
            {
                "notifications": [
                    {
                        "lootResult": {
                            "items": [
                                {"itemType": "AthenaCharacter:CID_X", "quantity": 1},
                                {"itemType": "Currency:MtxPurchaseBonus", "quantity": 800},
                            ]
                        }
                    }
                ]
            }
        )
        joined = "\n".join(lines)
        self.assertIn("granted: 1 x AthenaCharacter:CID_X", joined)
        self.assertIn("granted: 800 x Currency:MtxPurchaseBonus", joined)

    def test_filter_items_matches_template(self) -> None:
        items = {
            "1": {"templateId": "AthenaCharacter:CID_1"},
            "2": {"templateId": "AthenaPickaxe:Pickaxe_1"},
        }
        self.assertEqual(filter_items(items, "pickaxe"), [("2", "AthenaPickaxe:Pickaxe_1")])


if __name__ == "__main__":
    unittest.main()
