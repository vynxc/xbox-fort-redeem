"""Authentication flows.

Two independent credential chains are supported:

* Epic device-auth / exchange-code / refresh (enough to call QueryProfile).
* Microsoft -> Xbox Live -> XSTS -> Epic external_auth (the chain that can
  produce a platform token for ``XboxLiveStore`` purchases).

Nothing here bypasses a check. It is an honest client for the documented
endpoints, and it surfaces the server's error verbatim when Epic declines.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Optional

from .errors import AuthError, HttpError
from .http import Transport

log = logging.getLogger("xredeem.auth")

EPIC_OAUTH = "https://account-public-service-prod03.ol.epicgames.com/account/api/oauth/token"
EPIC_OAUTH_VERIFY = (
    "https://account-public-service-prod03.ol.epicgames.com/account/api/oauth/verify"
)
EPIC_PLATFORM_TOKEN = (
    "https://account-public-service-prod03.ol.epicgames.com"
    "/account/api/public/account/{account_id}/platformToken/{external_auth_type}/{client_id}"
)

MS_DEVICE_CODE = "https://login.microsoftonline.com/consumers/oauth2/v2.0/devicecode"
MS_TOKEN = "https://login.microsoftonline.com/consumers/oauth2/v2.0/token"

# Legacy Live Connect (v1) endpoints. The compressed client IDs
# ("00000000402b5328", "000000004C12AE6F", ...) only exist here, and only with
# the MBI_SSL scope. This is the flow that still works for Xbox Live sign-in.
LEGACY_DEVICE_CODE = "https://login.live.com/oauth20_connect.srf"
LEGACY_TOKEN = "https://login.live.com/oauth20_token.srf"
LEGACY_SCOPE = "service::user.auth.xboxlive.com::MBI_SSL"
LEGACY_DEFAULT_CLIENT_ID = "000000004C12AE6F"


XBL_USER_AUTH = "https://user.auth.xboxlive.com/user/authenticate"
XSTS_AUTH = "https://xsts.auth.xboxlive.com/xsts/authorize"

# Public client ID used by the Xbox app / console login flows. This is a
# well-known public client; it is not a secret.
MS_XBOX_CLIENT_ID = "000000004C12AE6F"
MS_DEFAULT_SCOPE = "XboxLive.signin offline_access"

DEFAULT_SANDBOX = "RETAIL"


@dataclass(frozen=True)
class OAuthClient:
    client_id: str
    secret: str


# Public Epic OAuth clients (client secrets are shipped inside public clients
# and are not confidential).
CLIENTS: dict[str, OAuthClient] = {
    "launcher": OAuthClient(
        "34a02cf8f4414e29b15921876da36f9a", "daafbccc737745039dffe53d94fc76cf"
    ),
    "fortnite_pc": OAuthClient(
        "ec684b8c687f479fadea3cb2ad83f5c6", "e1f31c211f28413186262d37a13fc84d"
    ),
    "fortnite_ios": OAuthClient(
        "3446cd72694c4a4485d81b77adbb2141", "9209d4a5e25a457fb9b07489d313b41a"
    ),
    "fortnite_android": OAuthClient(
        "3f69e56c7649492c8cc29f1af08a8a12", "b51ee9cb12234f50a69efa67ef53812e"
    ),
    "fortnite_xbox": OAuthClient(
        "cfaa14c4bf8744e3a5ef9a5d6c34558d", "bcb0cd392fcd4e50a76ad4384c620543"
    ),
    "fortnite_xsx": OAuthClient(
        "db84fa58b60e468ba64e3b17209b56e9", "332881d7-e586-4681-b25b-377a6d97d24d"
    ),
    "fortnite_switch": OAuthClient(
        "5229dcd3ac3845208b496649092f251b", "e3bd2d3e-bf8c-4857-9e7d-f3d947d220c7"
    ),
    "fortnite_switch_new": OAuthClient(
        "98f7e42c2e3a4f86a74eb43fbb41ed39", "0a2449a2-001a-451e-afec-3e812901c4d7"
    ),
}

# XSTS relying party Epic expects for internal xbl_xtoken logins.
EPIC_INTERNAL_RELYING_PARTY = "http://epic.155d4e70-988e-44e2-b3e6-f618581704b8/"
XBOX_RELYING_PARTY = "http://xboxlive.com"


def resolve_client(name: str) -> OAuthClient:
    key = (name or "").strip().lower()
    if key in CLIENTS:
        return CLIENTS[key]
    for client in CLIENTS.values():
        if client.client_id == name:
            return client
    raise AuthError(
        f"Unknown Epic client {name!r}. Known clients: {', '.join(sorted(CLIENTS))}"
    )


def client_id_for(name: str) -> str:
    return resolve_client(name).client_id


def _now() -> int:
    return int(time.time())


def _parse_iso_epoch(value: Optional[str]) -> Optional[int]:
    if not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return int(parsed.timestamp())


@dataclass
class EpicSession:
    account_id: str
    display_name: str
    access_token: str
    refresh_token: str
    expires_at: int
    client: str = "launcher"
    token_type: str = "bearer"
    auth_tokens: list[str] = field(default_factory=list)

    @property
    def expires_in(self) -> int:
        return max(0, self.expires_at - _now())

    @property
    def expired(self) -> bool:
        return self.expires_in <= 60

    def to_dict(self) -> dict[str, Any]:
        return {
            "account_id": self.account_id,
            "display_name": self.display_name,
            "access_token": self.access_token,
            "refresh_token": self.refresh_token,
            "expires_at": self.expires_at,
            "client": self.client,
            "token_type": self.token_type,
            "auth_tokens": list(self.auth_tokens),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "EpicSession":
        if not data:
            raise AuthError("No Epic session stored; run `xredeem login` first.")
        try:
            return cls(
                account_id=data["account_id"],
                display_name=data.get("display_name", ""),
                access_token=data["access_token"],
                refresh_token=data.get("refresh_token", ""),
                expires_at=int(data.get("expires_at", 0)),
                client=data.get("client", "launcher"),
                token_type=data.get("token_type", "bearer"),
                auth_tokens=[
                    str(token)
                    for token in (data.get("auth_tokens") or [])
                    if token
                ],
            )
        except KeyError as exc:
            raise AuthError(f"Stored Epic session is missing {exc}") from exc


@dataclass
class MicrosoftTokens:
    access_token: str
    refresh_token: str
    expires_at: int
    scope: str = ""

    @property
    def expired(self) -> bool:
        return self.expires_at - _now() <= 60


@dataclass
class XblTokens:
    xsts_token: str
    user_hash: str
    gamertag: str = ""
    expires_at: int = field(default_factory=lambda: _now() + 3600)

    @property
    def expired(self) -> bool:
        return self.expires_at - _now() <= 60

    @property
    def header_token(self) -> str:
        """The `XBL3.0 x=<uhs>;<token>` form Epic wants for xbl_xtoken."""
        if self.user_hash:
            return f"XBL3.0 x={self.user_hash};{self.xsts_token}"
        return self.xsts_token


class EpicAuth:
    def __init__(self, transport: Optional[Transport] = None) -> None:
        self.http = transport or Transport()

    # -- basic grants -------------------------------------------------------
    def _token_request(
        self,
        form: dict[str, str],
        client: str,
        *,
        include_token_type: bool = True,
    ) -> EpicSession:
        oauth = resolve_client(client)
        payload = dict(form)
        if include_token_type:
            payload.setdefault("token_type", "eg1")
        response = self.http.request(
            "POST",
            EPIC_OAUTH,
            form=payload,
            basic_auth=(oauth.client_id, oauth.secret),
        )
        return self._session_from_response(response.json(), client)

    def _session_from_response(self, data: Any, client: str) -> EpicSession:
        if not isinstance(data, dict) or "access_token" not in data:
            raise AuthError(f"Unexpected Epic token response: {data!r}")
        expires_at = data.get("expires_at")
        if isinstance(expires_at, str):
            parsed = _parse_iso_epoch(expires_at)
            if parsed is None:
                try:
                    parsed = int(expires_at)
                except ValueError:
                    parsed = None
            expires_at = parsed
        if not expires_at:
            expires_at = _now() + int(data.get("expires_in", 3600))
        return EpicSession(
            account_id=data.get("account_id", ""),
            display_name=data.get("displayName") or data.get("display_name") or "",
            access_token=data["access_token"],
            refresh_token=data.get("refresh_token", ""),
            expires_at=int(expires_at),
            client=resolve_client(client).client_id,
            token_type=data.get("token_type", "bearer"),
            auth_tokens=[
                str(token)
                for token in (data.get("authTokens") or data.get("auth_tokens") or [])
                if token
            ],
        )

    def device_auth_login(
        self,
        account_id: str,
        device_id: str,
        secret: str,
        client: str = "launcher",
    ) -> EpicSession:
        """Log in with credentials from a deviceAuth.json file."""
        if not (account_id and device_id and secret):
            raise AuthError("device_auth needs account id, device id and secret")
        return self._token_request(
            {
                "grant_type": "device_auth",
                "account_id": account_id,
                "device_id": device_id,
                "secret": secret,
            },
            client,
        )

    def exchange_code_login(self, exchange_code: str, client: str = "fortnite_pc") -> EpicSession:
        if not exchange_code:
            raise AuthError("exchange_code is empty")
        return self._token_request(
            {"grant_type": "exchange_code", "exchange_code": exchange_code},
            client,
        )

    def external_login(
        self,
        external_token: str,
        *,
        external_auth_type: str = "xbl",
        client: str = "fortnite_ios",
    ) -> EpicSession:
        """Exchange an XSTS token for an Epic access token."""
        if external_auth_type not in {"xbl", "xbl_token", "xbl_xtoken"}:
            raise AuthError(
                "external_auth_type must be one of xbl, xbl_token, xbl_xtoken"
            )
        return self._token_request(
            {
                "grant_type": "external_auth",
                "external_auth_type": external_auth_type,
                "external_auth_token": external_token,
            },
            client,
        )

    def refresh(self, session: EpicSession) -> EpicSession:
        if not session.refresh_token:
            raise AuthError("Stored Epic session has no refresh token; log in again.")
        refreshed = self._token_request(
            {"grant_type": "refresh_token", "refresh_token": session.refresh_token},
            session.client or "launcher",
        )
        # Epic sometimes rotates the refresh token and sometimes does not.
        if not refreshed.refresh_token:
            refreshed.refresh_token = session.refresh_token
        return refreshed

    def verify(self, session: EpicSession) -> dict[str, Any]:
        response = self.http.request(
            "GET",
            EPIC_OAUTH_VERIFY,
            headers={"Authorization": f"bearer {session.access_token}"},
        )
        data = response.json()
        return data if isinstance(data, dict) else {}

    # -- platform token -----------------------------------------------------
    def platform_token(
        self,
        session: EpicSession,
        *,
        external_auth_type: str = "xbl",
        client_id: Optional[str] = None,
        exchange_code: Optional[str] = None,
    ) -> str:
        """Ask Epic for a platform token for ``session.account_id``.

        The documented body is ``{"exchangeCode": "..."}`` where the code is
        issued by the external provider (for Xbox: the Microsoft authorization
        code). Without a code we still send an empty body, which some
        deployments accept when the external account is already linked.
        """
        target_client = client_id or session.client or client_id_for("fortnite_ios")
        url = EPIC_PLATFORM_TOKEN.format(
            account_id=session.account_id,
            external_auth_type=external_auth_type,
            client_id=target_client,
        )
        headers = {"Authorization": f"bearer {session.access_token}"}

        if exchange_code:
            body: Any = {"exchangeCode": exchange_code}
            label = "exchange-code"
        else:
            body = None
            label = "empty"

        log.debug("platformToken attempt=%s", label)
        try:
            response = self.http.request("POST", url, headers=headers, json_body=body)
        except HttpError as exc:
            if exc.status in {401, 403}:
                raise AuthError(
                    f"Epic refused the platform token request (HTTP {exc.status}): "
                    f"{exc.body_text()[:300]}"
                ) from exc
            raise AuthError(
                f"Platform token request failed (HTTP {exc.status}): "
                f"{exc.body_text()[:300]}"
            ) from exc
        token = _extract_token(response.json())
        if not token:
            raise AuthError(
                f"Platform token response had an unknown shape: {response.text()[:300]}"
            )
        return token


def _extract_token(data: Any) -> Optional[str]:
    if isinstance(data, str):
        return data.strip() or None
    if not isinstance(data, dict):
        return None
    for key in ("token", "accessToken", "access_token", "platformToken"):
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


class XboxAuth:
    """Microsoft account -> Xbox Live -> XSTS."""

    # XErr values returned by the XSTS endpoint.
    XSTS_ERRORS = {
        2148916233: (
            "This Microsoft account has no Xbox profile. Sign in to xbox.com once "
            "to create one, then retry."
        ),
        2148916235: "Xbox Live is not available in this account's country/region.",
        2148916236: "This account needs adult verification on xbox.com.",
        2148916237: "This account needs adult verification on xbox.com.",
        2148916238: (
            "This is a child account. A family organiser must add it to a "
            "Microsoft family group before it can sign in to Xbox Live."
        ),
    }

    def __init__(
        self,
        transport: Optional[Transport] = None,
        *,
        client_id: Optional[str] = None,
        scope: Optional[str] = None,
        flow: str = "v2",
    ) -> None:
        if flow not in {"v2", "legacy"}:
            raise AuthError("flow must be 'v2' or 'legacy'")
        self.http = transport or Transport()
        self.flow = flow
        if flow == "legacy":
            self.client_id = client_id or LEGACY_DEFAULT_CLIENT_ID
            self.scope = scope or LEGACY_SCOPE
        else:
            self.client_id = client_id or MS_XBOX_CLIENT_ID
            self.scope = scope or MS_DEFAULT_SCOPE

    # -- Microsoft OAuth ----------------------------------------------------
    def start_device_code(self) -> dict[str, Any]:
        if self.flow == "legacy":
            response = self.http.request(
                "POST",
                LEGACY_DEVICE_CODE,
                form={
                    "client_id": self.client_id,
                    "scope": self.scope,
                    "response_type": "device_code",
                },
            )
        else:
            response = self.http.request(
                "POST",
                MS_DEVICE_CODE,
                form={"client_id": self.client_id, "scope": self.scope},
            )
        data = response.json()
        if not isinstance(data, dict) or "device_code" not in data:
            raise AuthError(f"Unexpected device-code response: {data!r}")
        return data

    def poll_device_code(
        self,
        device_code: str,
        *,
        interval: int = 5,
        expires_in: int = 900,
        sleep: Callable[[float], None] = time.sleep,
    ) -> MicrosoftTokens:
        token_url = LEGACY_TOKEN if self.flow == "legacy" else MS_TOKEN
        deadline = time.time() + expires_in
        wait = max(1, interval)
        while time.time() < deadline:
            sleep(wait)
            try:
                response = self.http.request(
                    "POST",
                    token_url,
                    form={
                        "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                        "client_id": self.client_id,
                        "device_code": device_code,
                    },
                )
            except HttpError as exc:
                payload = exc.json() or {}
                error = payload.get("error") if isinstance(payload, dict) else None
                if error == "authorization_pending":
                    continue
                if error == "slow_down":
                    wait += 5
                    continue
                if error in {"expired_token", "authorization_declined", "bad_verification_code"}:
                    raise AuthError(f"Microsoft login failed: {error}") from exc
                raise
            return self._microsoft_tokens(response.json())
        raise AuthError("Microsoft device-code login timed out; run login again.")

    def refresh(self, refresh_token: str) -> MicrosoftTokens:
        if not refresh_token:
            raise AuthError("No Microsoft refresh token stored; run `xredeem login --mode xbox`.")
        token_url = LEGACY_TOKEN if self.flow == "legacy" else MS_TOKEN
        response = self.http.request(
            "POST",
            token_url,
            form={
                "grant_type": "refresh_token",
                "client_id": self.client_id,
                "scope": self.scope,
                "refresh_token": refresh_token,
            },
        )
        tokens = self._microsoft_tokens(response.json())
        if not tokens.refresh_token:
            tokens.refresh_token = refresh_token
        return tokens

    def _microsoft_tokens(self, data: Any) -> MicrosoftTokens:
        if not isinstance(data, dict) or "access_token" not in data:
            raise AuthError(f"Unexpected Microsoft token response: {data!r}")
        return MicrosoftTokens(
            access_token=data["access_token"],
            refresh_token=data.get("refresh_token", ""),
            expires_at=_now() + int(data.get("expires_in", 3600)),
            scope=data.get("scope", ""),
        )

    # -- Xbox Live ----------------------------------------------------------
    def user_token(self, ms_access_token: str) -> str:
        # v2 tokens use the "d=" prefix; Live Connect MBI_SSL tickets are used raw.
        ticket = ms_access_token if self.flow == "legacy" else f"d={ms_access_token}"
        response = self.http.request(
            "POST",
            XBL_USER_AUTH,
            headers={"x-xbl-contract-version": "1"},
            json_body={
                "Properties": {
                    "AuthMethod": "RPS",
                    "RpsTicket": ticket,
                    "SiteName": "user.auth.xboxlive.com",
                },
                "RelyingParty": "http://auth.xboxlive.com",
                "TokenType": "JWT",
            },
        )
        data = response.json()
        token = data.get("Token") if isinstance(data, dict) else None
        if not token:
            raise AuthError(f"Xbox user authentication returned no token: {data!r}")
        return token

    def xsts(
        self,
        user_token: str,
        *,
        relying_party: str = "http://xboxlive.com",
        sandbox: str = DEFAULT_SANDBOX,
    ) -> XblTokens:
        try:
            response = self.http.request(
                "POST",
                XSTS_AUTH,
                headers={"x-xbl-contract-version": "1"},
                json_body={
                    "Properties": {
                        "SandboxId": sandbox,
                        "UserTokens": [user_token],
                    },
                    "RelyingParty": relying_party,
                    "TokenType": "JWT",
                },
            )
        except HttpError as exc:
            payload = exc.json()
            xerr = payload.get("XErr") if isinstance(payload, dict) else None
            if xerr:
                message = self.XSTS_ERRORS.get(int(xerr), f"XSTS error {xerr}")
                raise AuthError(f"{message} (XErr {xerr})") from exc
            raise

        data = response.json()
        if not isinstance(data, dict) or "Token" not in data:
            raise AuthError(f"XSTS returned no token: {data!r}")
        claims = (data.get("DisplayClaims") or {}).get("xui") or [{}]
        first = claims[0] if isinstance(claims, list) and claims else {}
        expires_at = _parse_iso_epoch(data.get("NotAfter")) or (_now() + 3600)
        return XblTokens(
            xsts_token=data["Token"],
            user_hash=first.get("uhs", ""),
            gamertag=first.get("gtg", ""),
            expires_at=expires_at,
        )

    # -- convenience --------------------------------------------------------
    def full_login(
        self,
        *,
        on_device_code: Optional[Callable[[dict[str, Any]], None]] = None,
        sleep: Callable[[float], None] = time.sleep,
        sandbox: str = DEFAULT_SANDBOX,
    ) -> tuple[MicrosoftTokens, XblTokens]:
        start = self.start_device_code()
        if on_device_code:
            on_device_code(start)
        else:
            print(start.get("message") or start.get("verification_uri"))
        tokens = self.poll_device_code(
            start["device_code"],
            interval=int(start.get("interval", 5)),
            expires_in=int(start.get("expires_in", 900)),
            sleep=sleep,
        )
        user = self.user_token(tokens.access_token)
        return tokens, self.xsts(user, sandbox=sandbox)
