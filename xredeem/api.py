"""Fortnite API calls: profile reads and the real-money purchase redemption."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Optional

from .errors import ApiError, SafetyError
from .http import Response, Transport

log = logging.getLogger("xredeem.api")

FORTNITE_API = "https://fortnite-public-service-prod11.ol.epicgames.com"
REDEEM_OPERATION = "RedeemRealMoneyPurchases"
QUERY_OPERATION = "QueryProfile"

# Store identifiers present in the extracted GameSubCatalog SDK.
APP_STORES = {
    "EpicPurchasingService": 1,
    "PlayStation4Store": 6,
    "XboxLiveStore": 7,
    "NintendoEShop": 8,
    "SamsungGalaxyAppStore": 9,
    "MicrosoftStore": 10,
    "PlayStation5Store": 11,
}

# Confirmed 2026-12-03: the live backend rejects XboxLiveStore with
# "AppStore XBOX_LIVE doesn't have a valid RMT accessor". MicrosoftStore (10)
# is the store that actually redeems Xbox purchases, and the authTokens entry
# must be the XSTS header form "XBL3.0 x=<uhs>;<token>".
DEFAULT_XBOX_STORE = "MicrosoftStore"

ALLOWED_REFRESH_TYPES = {"Default", "UpdateOfflineAuth", "ForceAll", "ForceCurrent", "None"}
# This tool will not attempt to talk the server out of verifying a purchase.
# Only the documented default plus an explicit no-override value are accepted.
ALLOWED_VERIFIER_MODES = {"DefaultToConfig", "None"}

PROTECTED_FIELDS = {
    "appStore",
    "authTokens",
    "receiptIds",
    "refreshType",
    "verifierModeOverride",
}


@dataclass
class RedeemRequest:
    app_store: str = DEFAULT_XBOX_STORE
    auth_tokens: list[str] = field(default_factory=list)
    receipt_ids: list[str] = field(default_factory=list)
    refresh_type: str = "ForceAll"
    verifier_mode_override: str = "DefaultToConfig"
    purchase_correlation_id: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def validate(self) -> None:
        if not self.app_store:
            raise SafetyError("appStore is required (for Xbox use XboxLiveStore)")
        if self.app_store not in APP_STORES:
            log.warning(
                "appStore %r is not in the known SDK enum; sending it anyway",
                self.app_store,
            )
        if self.refresh_type not in ALLOWED_REFRESH_TYPES:
            raise SafetyError(
                f"refreshType must be one of {sorted(ALLOWED_REFRESH_TYPES)}, "
                f"got {self.refresh_type!r}"
            )
        if self.verifier_mode_override not in ALLOWED_VERIFIER_MODES:
            raise SafetyError(
                "This tool only sends verifierModeOverride="
                f"{sorted(ALLOWED_VERIFIER_MODES)}. It will not attempt to bypass "
                "purchase verification."
            )
        if not self.auth_tokens:
            raise SafetyError(
                "No auth tokens available. A platform token (or Xbox XSTS token) "
                "is required; run `xredeem login --mode xbox` first."
            )
        clean_tokens = [token.strip() for token in self.auth_tokens if token and token.strip()]
        if not clean_tokens:
            raise SafetyError("authTokens is empty after trimming")
        clean_receipts = [r.strip() for r in self.receipt_ids if r and r.strip()]
        if len(clean_receipts) != len(self.receipt_ids):
            raise SafetyError("receiptIds contains an empty value")
        self.auth_tokens = clean_tokens
        self.receipt_ids = clean_receipts

        for key in PROTECTED_FIELDS:
            if key in self.extra:
                raise SafetyError(f"--param cannot override {key}")

    def to_payload(self) -> dict[str, Any]:
        payload = {
            "appStore": self.app_store,
            "authTokens": list(self.auth_tokens),
            "receiptIds": list(self.receipt_ids),
            "refreshType": self.refresh_type,
            "verifierModeOverride": self.verifier_mode_override,
            "purchaseCorrelationId": self.purchase_correlation_id,
        }
        payload.update(self.extra)
        return payload


@dataclass
class RedeemResult:
    status: int
    payload: Any
    profile_id: str

    @property
    def ok(self) -> bool:
        if not 200 <= self.status < 300:
            return False
        if isinstance(self.payload, dict):
            if self.payload.get("success") is False:
                return False
            if self.payload.get("errorCode"):
                return False
        return True


def _first_profile(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {}
    changes = payload.get("profileChanges")
    if isinstance(changes, list) and changes:
        first = changes[0]
        if isinstance(first, dict) and isinstance(first.get("profile"), dict):
            return first["profile"]
    profile = payload.get("profile")
    return profile if isinstance(profile, dict) else {}


def profile_items(payload: Any) -> dict[str, Any]:
    items = _first_profile(payload).get("items")
    return items if isinstance(items, dict) else {}


def summarize(payload: Any) -> list[str]:
    """Pull the human-interesting bits out of an unknown-shaped response."""
    lines: list[str] = []
    if not isinstance(payload, dict):
        return lines

    for key in ("success", "errorCode", "errorMessage", "message", "status"):
        if key in payload:
            lines.append(f"{key}: {payload[key]}")

    granted = payload.get("itemsGranted") or payload.get("grantedItems")
    if granted:
        lines.append(f"itemsGranted: {granted}")

    notifications = payload.get("notifications")
    if isinstance(notifications, list):
        for note in notifications:
            if isinstance(note, dict):
                text = note.get("message") or note.get("title")
                if text:
                    lines.append(f"notification: {text}")
                loot = note.get("lootResult") or {}
                entries = loot.get("items") if isinstance(loot, dict) else None
                if isinstance(entries, list):
                    for entry in entries:
                        if isinstance(entry, dict):
                            lines.append(
                                f"granted: {entry.get('quantity', 1)} x "
                                f"{entry.get('itemType', '?')}"
                            )

    items = profile_items(payload)
    if items:
        lines.append(f"profile items after call: {len(items)}")

    changes = payload.get("profileChanges")
    if isinstance(changes, list) and changes:
        change = changes[0] if isinstance(changes[0], dict) else {}
        diff = change.get("diff")
        if isinstance(diff, list) and diff:
            lines.append(f"profile diff entries: {len(diff)}")
    return lines


class EpicApi:
    def __init__(
        self,
        access_token: str,
        account_id: str,
        transport: Optional[Transport] = None,
        base_url: str = FORTNITE_API,
    ) -> None:
        self.access_token = access_token
        self.account_id = account_id
        self.http = transport or Transport()
        self.base_url = base_url.rstrip("/")

    def _url(self, operation: str, profile_id: str, rvn: int = -1) -> str:
        return (
            f"{self.base_url}/fortnite/api/game/v2/profile/"
            f"{self.account_id}/client/{operation}?profileId={profile_id}&rvn={rvn}"
        )

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"bearer {self.access_token}"}

    def query_profile(self, profile_id: str = "athena", rvn: int = -1) -> dict[str, Any]:
        response = self.http.request(
            "POST",
            self._url(QUERY_OPERATION, profile_id, rvn),
            headers=self._headers(),
            json_body={},
        )
        data = response.json()
        if not isinstance(data, dict):
            raise ApiError(f"Unexpected QueryProfile response: {data!r}")
        return data

    def redeem_real_money_purchases(
        self, request: RedeemRequest, profile_id: str = "common_core"
    ) -> RedeemResult:
        request.validate()
        response: Response = self.http.request(
            "POST",
            self._url(REDEEM_OPERATION, profile_id),
            headers=self._headers(),
            json_body=request.to_payload(),
        )
        try:
            payload = response.json()
        except ValueError:
            payload = response.text()
        return RedeemResult(status=response.status, payload=payload, profile_id=profile_id)


def diff_item_ids(before: Iterable[str], after: Iterable[str]) -> list[str]:
    return sorted(set(after) - set(before))


def filter_items(
    items: Mapping[str, Any], needle: Optional[str] = None, limit: int = 25
) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []
    lowered = (needle or "").lower()
    for item_id, item in items.items():
        if not isinstance(item, dict):
            continue
        template = str(item.get("templateId", ""))
        if lowered and lowered not in template.lower() and lowered not in item_id.lower():
            continue
        rows.append((item_id, template))
        if len(rows) >= limit:
            break
    return rows
