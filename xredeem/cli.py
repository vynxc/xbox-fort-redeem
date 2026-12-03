"""Command-line interface for the redemption research tool."""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
import urllib.parse
from pathlib import Path
from typing import Any, Optional

from . import __version__
from .api import (
    ALLOWED_REFRESH_TYPES,
    APP_STORES,
    DEFAULT_XBOX_STORE,
    RedeemRequest,
    EpicApi,
    diff_item_ids,
    filter_items,
    profile_items,
    summarize,
)
from .auth import (
    DEFAULT_SANDBOX,
    EPIC_INTERNAL_RELYING_PARTY,
    XBOX_RELYING_PARTY,
    EpicAuth,
    EpicSession,
    XblTokens,
    XboxAuth,
)
from .errors import AuthError, HttpError, SafetyError, XRedeemError
from .http import Transport
from .store import SessionStore

log = logging.getLogger("xredeem")


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------
def mask(value: str) -> str:
    if not value:
        return "<empty>"
    if len(value) <= 12:
        return value[:2] + "..." + value[-2:]
    return f"{value[:6]}...{value[-4:]} (len {len(value)})"


def human_duration(seconds: int) -> str:
    seconds = max(0, int(seconds))
    if seconds < 90:
        return f"{seconds}s"
    minutes = seconds // 60
    if minutes < 90:
        return f"{minutes}m"
    hours = minutes // 60
    if hours < 48:
        return f"{hours}h"
    return f"{hours // 24}d"


def coerce(value: str) -> Any:
    lowered = value.strip().lower()
    if lowered in {"true", "false"}:
        return lowered == "true"
    if lowered in {"null", "none"}:
        return None
    try:
        return int(value)
    except ValueError:
        pass
    try:
        return float(value)
    except ValueError:
        return value


def parse_params(pairs: list[str]) -> dict[str, Any]:
    extra: dict[str, Any] = {}
    for pair in pairs or []:
        if "=" not in pair:
            raise XRedeemError(f"--param expects key=value, got {pair!r}")
        key, value = pair.split("=", 1)
        key = key.strip()
        if not key:
            raise XRedeemError(f"--param has an empty key: {pair!r}")
        extra[key] = coerce(value)
    return extra


def parse_device_auth(value: str) -> tuple[str, str, str]:
    path = Path(value).expanduser()
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise AuthError(f"Could not read device auth file {path}: {exc}") from exc
        try:
            return (
                str(data["accountId"]),
                str(data["deviceId"]),
                str(data["secret"]),
            )
        except KeyError as exc:
            raise AuthError(f"device auth file {path} is missing {exc}") from exc

    parts = value.split(":")
    if len(parts) != 3 or not all(parts):
        raise AuthError(
            "Device auth must be ACCOUNT_ID:DEVICE_ID:SECRET or a path to deviceAuth.json"
        )
    return parts[0], parts[1], parts[2]


def redacted_payload(payload: dict[str, Any]) -> dict[str, Any]:
    copy = dict(payload)
    tokens = copy.get("authTokens")
    if isinstance(tokens, list):
        copy["authTokens"] = [mask(str(token)) for token in tokens]
    return copy


def extract_exchange_code(value: Optional[str]) -> Optional[str]:
    """Accept either a bare code or the full redirect URL containing ?code=."""
    if not value:
        return None
    text = value.strip().strip('"').strip("'")
    if "code=" in text:
        query = urllib.parse.urlparse(text).query
        codes = urllib.parse.parse_qs(query).get("code")
        if codes:
            return codes[0]
    return text


# ---------------------------------------------------------------------------
# context
# ---------------------------------------------------------------------------
class Context:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.http = Transport(
            timeout=float(getattr(args, "timeout", 30.0)),
            retries=int(getattr(args, "retries", 2)),
        )
        session_path = getattr(args, "session", None)
        self.store = SessionStore(Path(session_path).expanduser() if session_path else None)
        self.epic_auth = EpicAuth(self.http)

    # -- session accessors --------------------------------------------------
    def data(self) -> dict[str, Any]:
        return self.store.load()

    def epic_session(self) -> EpicSession:
        data = self.data()
        return EpicSession.from_dict(data.get("epic") or {})

    def fresh_epic(self) -> EpicSession:
        session = self.epic_session()
        if session.expired:
            log.debug("Epic access token expired; refreshing")
            session = self.epic_auth.refresh(session)
            self.store.update(epic=session.to_dict())
        return session

    def xsts(self, *, force: bool = False) -> Optional[XblTokens]:
        data = self.data()
        xbox = data.get("xbox") or {}
        token = xbox.get("xsts_token")
        expires_at = int(xbox.get("xsts_expires_at") or 0)
        if token and not force and expires_at - time.time() > 60:
            return XblTokens(
                xsts_token=token,
                user_hash=xbox.get("user_hash", ""),
                gamertag=xbox.get("gamertag", ""),
                expires_at=expires_at,
            )

        refresh_token = xbox.get("ms_refresh_token")
        if not refresh_token:
            return None

        flow = str(xbox.get("ms_flow") or "v2")
        client_id = xbox.get("ms_client_id") or None
        relying_party = xbox.get("xbl_relying_party") or XBOX_RELYING_PARTY
        auth = XboxAuth(self.http, client_id=client_id, flow=flow)

        log.info("Refreshing Microsoft token and Xbox Live (XSTS) authorization via %s", flow)
        ms = auth.refresh(refresh_token)
        user_token = auth.user_token(ms.access_token)
        tokens = auth.xsts(
            user_token, relying_party=relying_party, sandbox=self.args.sandbox
        )
        self._save_xbox(
            ms.refresh_token or refresh_token,
            tokens,
            flow=flow,
            client_id=auth.client_id,
            relying_party=relying_party,
        )
        return tokens

    def _save_xbox(
        self,
        ms_refresh_token: str,
        tokens: XblTokens,
        *,
        flow: str,
        client_id: str,
        relying_party: str,
    ) -> None:
        self.store.update(
            xbox={
                "ms_refresh_token": ms_refresh_token,
                "ms_flow": flow,
                "ms_client_id": client_id,
                "xbl_relying_party": relying_party,
                "xsts_token": tokens.xsts_token,
                "xsts_expires_at": tokens.expires_at,
                "user_hash": tokens.user_hash,
                "gamertag": tokens.gamertag,
            }
        )
        log.debug("Stored refreshed Xbox credentials (file mode 0600)")

    def api(self, session: EpicSession) -> EpicApi:
        return EpicApi(session.access_token, session.account_id, self.http)


# ---------------------------------------------------------------------------
# commands
# ---------------------------------------------------------------------------
def cmd_login(ctx: Context, args: argparse.Namespace) -> int:
    if args.mode == "xbox":
        return _login_xbox(ctx, args)
    return _login_epic(ctx, args)


def _start_xbox_device(
    ctx: Context, args: argparse.Namespace
) -> tuple[XboxAuth, dict[str, Any]]:
    requested = getattr(args, "flow", "auto")
    client_id = getattr(args, "ms_client_id", None)

    if requested == "auto":
        try:
            auth = XboxAuth(ctx.http, client_id=client_id, flow="v2")
            return auth, auth.start_device_code()
        except HttpError as exc:
            payload = exc.json() or {}
            error = payload.get("error") if isinstance(payload, dict) else None
            if exc.status != 400 or error != "unauthorized_client":
                raise
            log.info(
                "The v2 endpoint rejected client %s; falling back to Live Connect v1",
                auth.client_id,
            )
            requested = "legacy"

    auth = XboxAuth(ctx.http, client_id=client_id, flow=requested)
    return auth, auth.start_device_code()


def _login_xbox(ctx: Context, args: argparse.Namespace) -> int:
    auth_type = args.auth_type
    relying_party = (
        EPIC_INTERNAL_RELYING_PARTY
        if auth_type == "xbl_xtoken"
        else XBOX_RELYING_PARTY
    )

    if args.resume:
        xbl = ctx.xsts()
        if not xbl:
            raise AuthError(
                "No stored Xbox credentials to resume with. Run login without --resume."
            )
        print(f"Resuming with stored Xbox credentials ({xbl.gamertag or 'unknown'}).")
    else:
        print("Starting Microsoft device-code login (no password is typed into this tool).")
        print("A code and URL will be shown; open the URL and enter the code.\n")

        def show(data: dict[str, Any]) -> None:
            print(f"  URL:  {data.get('verification_uri') or data.get('verification_url')}")
            print(f"  Code: {data.get('user_code')}")
            message = data.get("message")
            if message:
                print(f"\n  {message}")

        auth, start = _start_xbox_device(ctx, args)
        print(f"Device-code flow: {auth.flow} (client {auth.client_id})\n")
        show(start)

        ms_tokens = auth.poll_device_code(
            start["device_code"],
            interval=int(start.get("interval", 5)),
            expires_in=int(start.get("expires_in", 900)),
        )
        user_token = auth.user_token(ms_tokens.access_token)
        xbl = auth.xsts(
            user_token, relying_party=relying_party, sandbox=args.sandbox
        )

        # Persist the Xbox half immediately: if the Epic exchange fails we can
        # retry with `login --resume` without asking the user to sign in again.
        ctx.store.update(
            xbox={
                "ms_refresh_token": ms_tokens.refresh_token,
                "ms_flow": auth.flow,
                "ms_client_id": auth.client_id,
                "xbl_relying_party": relying_party,
                "xsts_token": xbl.xsts_token,
                "xsts_expires_at": xbl.expires_at,
                "user_hash": xbl.user_hash,
                "gamertag": xbl.gamertag,
            }
        )

    print("\nMicrosoft/Xbox authentication succeeded.")
    if xbl.gamertag:
        print(f"Xbox gamertag: {xbl.gamertag}")

    external_token = xbl.header_token if auth_type == "xbl_xtoken" else xbl.xsts_token
    candidates = (
        [args.client]
        if args.client
        else ["fortnite_xbox", "fortnite_xsx", "fortnite_switch"]
    )

    session = None
    failures: list[str] = []
    for client in candidates:
        print(
            f"Exchanging XSTS token with Epic "
            f"(external_auth_type={auth_type}, client={client})..."
        )
        try:
            session = ctx.epic_auth.external_login(
                external_token, external_auth_type=auth_type, client=client
            )
            break
        except (AuthError, HttpError) as exc:
            detail = (
                exc.body_text()[:300] if isinstance(exc, HttpError) else str(exc)
            )
            print(f"  rejected: {detail}")
            failures.append(f"{client}: {detail}")

    if session is None:
        raise AuthError(
            "Every Epic client attempt was rejected. The Xbox credentials are "
            "saved, so `xredeem login --mode xbox --resume` retries without a "
            "new sign-in. Details: " + " | ".join(failures)
        )
    if not session.account_id:
        raise AuthError("Epic did not return an account id for this Xbox login")

    ctx.store.update(epic=session.to_dict())
    print(f"\nLinked Epic account: {session.display_name or '<unknown>'} ({session.account_id})")
    if session.auth_tokens:
        print(f"Platform auth tokens in response: {len(session.auth_tokens)}")
    print(f"Session saved to {ctx.store.path} (mode 0600)")
    return 0


def _login_epic(ctx: Context, args: argparse.Namespace) -> int:
    if args.device_auth:
        account_id, device_id, secret = parse_device_auth(args.device_auth)
        session = ctx.epic_auth.device_auth_login(
            account_id, device_id, secret, client=args.client or "launcher"
        )
    elif args.exchange_code:
        session = ctx.epic_auth.exchange_code_login(
            args.exchange_code, client=args.client or "launcher"
        )
    else:
        raise XRedeemError(
            "Epic login needs --device-auth or --exchange-code (or use --mode xbox)"
        )

    data = ctx.data()
    data["epic"] = session.to_dict()
    ctx.store.save(data)
    print(f"Logged in as {session.display_name or '<unknown>'} ({session.account_id})")
    print(f"Session saved to {ctx.store.path} (mode 0600)")
    return 0


def cmd_status(ctx: Context, args: argparse.Namespace) -> int:
    if not ctx.store.exists():
        print(f"No session at {ctx.store.path}. Run `xredeem login --mode xbox`.")
        return 1
    ctx.store.warn_if_insecure()
    data = ctx.data()
    epic_data = data.get("epic") or {}
    if not epic_data:
        print("Session has no Epic account. Run `xredeem login`.")
        return 1

    session = EpicSession.from_dict(epic_data)
    print(f"Session file : {ctx.store.path}")
    print(f"Epic account : {session.display_name or '<unknown>'} ({session.account_id})")
    print(f"Epic client  : {session.client}")
    print(f"Epic token   : expires in {human_duration(session.expires_in)}")
    if session.auth_tokens:
        print(f"Auth tokens  : {len(session.auth_tokens)} from login response")

    xbox = data.get("xbox") or {}
    if xbox:
        print(f"Xbox gamertag: {xbox.get('gamertag') or '<unknown>'}")
        if xbox.get("ms_flow"):
            print(f"MS flow      : {xbox.get('ms_flow')} ({xbox.get('ms_client_id', '')})")
        expires = int(xbox.get("xsts_expires_at") or 0)
        if expires:
            print(f"XSTS token   : expires in {human_duration(expires - int(time.time()))}")
        print(f"MS refresh   : {'present' if xbox.get('ms_refresh_token') else 'missing'}")

    if args.verify:
        info = ctx.epic_auth.verify(session)
        print("\n/oauth/verify:")
        for key, value in info.items():
            if "token" in key.lower():
                continue
            print(f"  {key}: {value}")
    return 0


def cmd_logout(ctx: Context, args: argparse.Namespace) -> int:
    if not ctx.store.exists():
        print("Nothing to remove.")
        return 0
    if not args.yes:
        try:
            answer = input(f"Delete {ctx.store.path}? [y/N] ").strip().lower()
        except EOFError:
            answer = ""
        if answer not in {"y", "yes"}:
            print("Cancelled.")
            return 1
    ctx.store.clear()
    print("Session deleted.")
    return 0


def cmd_profiles(ctx: Context, args: argparse.Namespace) -> int:
    session = ctx.fresh_epic()
    api = ctx.api(session)
    overall: dict[str, Any] = {}
    profiles = args.profile or ["athena"]

    for profile_id in profiles:
        data = api.query_profile(profile_id)
        items = profile_items(data)
        overall[profile_id] = {"count": len(items)}
        if args.json:
            overall[profile_id]["items"] = list(items.keys())
            continue
        print(f"{profile_id}: {len(items)} items")
        rows = filter_items(items, args.grep, args.limit)
        for item_id, template in rows:
            print(f"  {template or '<no templateId>'}  [{item_id}]")
        if args.grep and not rows:
            print(f"  (no item matching {args.grep!r})")
        if len(items) > len(rows) and not args.grep:
            print(f"  ... {len(items) - len(rows)} more (use --limit)")

    if args.json:
        print(json.dumps(overall, indent=2, sort_keys=True))
    return 0


def cmd_token(ctx: Context, args: argparse.Namespace) -> int:
    session = ctx.fresh_epic()
    if not args.platform:
        value = session.access_token
        label = "Epic access token"
    else:
        value = ctx.epic_auth.platform_token(
            session,
            external_auth_type=args.auth_type,
            client_id=args.platform_client,
            exchange_code=extract_exchange_code(args.platform_exchange_code),
        )
        session.auth_tokens = [value]
        ctx.store.update(epic=session.to_dict())
        print("Platform token saved to the session.")
        label = f"Platform token ({args.auth_type})"
    print(f"{label}: {value if args.show else mask(value)}")
    return 0


def cmd_redeem(ctx: Context, args: argparse.Namespace) -> int:
    session = ctx.fresh_epic()

    auth_tokens: list[str] = list(session.auth_tokens)
    xsts: Optional[XblTokens] = None
    platform_error: Optional[str] = None

    if auth_tokens:
        print(f"Using {len(auth_tokens)} platform auth token(s) from the login response.")
    else:
        xsts = ctx.xsts()

    if not auth_tokens and args.platform_exchange_code and not args.no_platform_token:
        try:
            platform_token = ctx.epic_auth.platform_token(
                session,
                external_auth_type=args.auth_type,
                client_id=args.platform_client,
                exchange_code=extract_exchange_code(args.platform_exchange_code),
            )
            auth_tokens.append(platform_token)
            session.auth_tokens = [platform_token]
            ctx.store.update(epic=session.to_dict())
            print(f"Platform token: {mask(platform_token)} (saved)")
        except AuthError as exc:
            platform_error = str(exc)
            log.warning("Platform token request failed: %s", exc)

    if not auth_tokens and args.xsts_fallback and xsts:
        auth_tokens.append(xsts.header_token)
        print(f"Using XSTS token as authTokens[0]: {mask(xsts.header_token)}")
    elif not auth_tokens:
        raise AuthError(
            "No platform token and no usable XSTS token. "
            "Run `xredeem login --mode xbox` again."
            + (f" Platform token error: {platform_error}" if platform_error else "")
        )

    for token in args.auth_token or []:
        auth_tokens.append(token)

    request = RedeemRequest(
        app_store=args.store,
        auth_tokens=auth_tokens,
        receipt_ids=args.receipt_id or [],
        refresh_type=args.refresh_type,
        verifier_mode_override=args.verifier_mode,
        purchase_correlation_id=args.correlation_id,
        extra=parse_params(args.param),
    )
    request.validate()
    payload = request.to_payload()

    print("\nRedeem plan")
    print(f"  account : {session.display_name or '<unknown>'} ({session.account_id})")
    print(f"  endpoint: /{args.profile}/client/RedeemRealMoneyPurchases")
    print(f"  profile : {args.profile}")
    print("  payload :")
    for line in json.dumps(redacted_payload(payload), indent=2).splitlines():
        print(f"    {line}")

    if args.dry_run:
        print("\nDry run: nothing was sent.")
        return 0

    if not args.yes:
        try:
            answer = input("\nSend this request? [y/N] ").strip().lower()
        except EOFError:
            answer = ""
        if answer not in {"y", "yes"}:
            print("Cancelled.")
            return 1

    api = ctx.api(session)
    before_items: Optional[dict[str, Any]] = None
    if args.check_profile:
        before_items = profile_items(api.query_profile(args.check_profile))

    try:
        result = api.redeem_real_money_purchases(request, profile_id=args.profile)
    except HttpError as exc:
        print(f"\nEpic returned HTTP {exc.status}.")
        body = exc.body_text()
        print(body[:4000] if body else "<empty body>")
        parsed = exc.json()
        if isinstance(parsed, dict):
            code = parsed.get("errorCode") or parsed.get("error")
            if code in {"errors.com.epicgames.modules.profiles.operation_forbidden"}:
                print(
                    "\nHint: the endpoint is disabled for this account/client, or the "
                    "platform token does not carry the entitlement."
                )
            if code in {"errors.com.epicgames.validation.validation_failed"}:
                print("\nHint: the payload or store value was rejected by validation.")
            if code == "errors.com.epicgames.modules.gamesubcatalog.invalid_parameter":
                print(
                    "\nHint: for Xbox use --store MicrosoftStore. "
                    "XboxLiveStore has no live RMT accessor."
                )
        return 4

    print(f"\nHTTP {result.status}")
    for line in summarize(result.payload):
        print(f"  {line}")

    if args.json:
        print(json.dumps(result.payload, indent=2, sort_keys=True))
    elif args.show_body:
        print(json.dumps(result.payload, indent=2, sort_keys=True))

    if args.save_response:
        path = Path(args.save_response).expanduser()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(result.payload, indent=2, sort_keys=True) + "\n")
        print(f"Response saved to {path}")

    if args.check_profile and before_items is not None:
        after_items = profile_items(api.query_profile(args.check_profile))
        new_ids = diff_item_ids(before_items.keys(), after_items.keys())
        print(f"\n{args.check_profile}: {len(before_items)} -> {len(after_items)} items")
        for item_id in new_ids[:50]:
            print(f"  new: {item_id}")

    if not result.ok:
        print("\nEpic did not report success. The request was rejected, not granted.")
        return 5
    print("\nEpic reported success.")
    return 0


# ---------------------------------------------------------------------------
# parser
# ---------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--session", default=argparse.SUPPRESS, help="session JSON path")
    common.add_argument(
        "--verbose", "-v", action="count", default=argparse.SUPPRESS, help="more logging"
    )
    common.add_argument(
        "--timeout", type=float, default=argparse.SUPPRESS, help="HTTP timeout seconds"
    )
    common.add_argument(
        "--retries", type=int, default=argparse.SUPPRESS, help="HTTP retry count"
    )
    common.add_argument(
        "--json", action="store_true", default=argparse.SUPPRESS, help="machine-readable output"
    )
    common.add_argument(
        "--sandbox",
        default=argparse.SUPPRESS,
        help="Xbox sandbox id (default RETAIL)",
    )

    parser = argparse.ArgumentParser(
        prog="xredeem",
        description=(
            "Research client for Epic's RedeemRealMoneyPurchases operation, with "
            "Xbox Live authentication. Only use it on an account and receipts you own."
        ),
        parents=[common],
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    login = sub.add_parser("login", parents=[common], help="link an Epic/Xbox account")
    login.add_argument("--mode", choices=["xbox", "epic"], default="xbox")
    login.add_argument(
        "--client",
        default=None,
        help="Epic OAuth client (launcher, fortnite_pc, fortnite_ios, fortnite_android)",
    )
    login.add_argument(
        "--auth-type",
        choices=["xbl", "xbl_token", "xbl_xtoken"],
        default="xbl_xtoken",
        help="Epic external_auth type used after XSTS (default xbl_xtoken)",
    )
    login.add_argument(
        "--resume",
        action="store_true",
        help="retry the Epic exchange using stored Xbox credentials",
    )
    login.add_argument(
        "--flow",
        choices=["auto", "v2", "legacy"],
        default="auto",
        help="Microsoft device-code flow (auto tries v2, then Live Connect v1)",
    )
    login.add_argument(
        "--ms-client-id",
        help="override the Microsoft client ID (compressed for legacy, GUID for v2)",
    )
    login.add_argument(
        "--device-auth",
        help="ACCOUNT_ID:DEVICE_ID:SECRET or a deviceAuth.json path (Epic mode)",
    )
    login.add_argument("--exchange-code", help="Epic exchange code (Epic mode)")
    login.set_defaults(func=cmd_login)

    status = sub.add_parser("status", parents=[common], help="show stored session")
    status.add_argument("--verify", action="store_true", help="call /oauth/verify")
    status.set_defaults(func=cmd_status)

    logout = sub.add_parser("logout", parents=[common], help="delete the stored session")
    logout.add_argument("--yes", action="store_true")
    logout.set_defaults(func=cmd_logout)

    profiles = sub.add_parser("profiles", parents=[common], help="query profiles")
    profiles.add_argument(
        "--profile", action="append", default=None, help="profile id (repeatable, default athena)"
    )
    profiles.add_argument("--grep", help="substring to match in templateId/item id")
    profiles.add_argument("--limit", type=int, default=25)
    profiles.set_defaults(func=cmd_profiles)

    token = sub.add_parser("token", parents=[common], help="print/refresh tokens")
    token.add_argument("--platform", action="store_true", help="fetch an Epic platform token")
    token.add_argument("--show", action="store_true", help="print the token unmasked")
    token.add_argument(
        "--auth-type", choices=["xbl", "xbl_token", "xbl_xtoken"], default="xbl"
    )
    token.add_argument("--platform-client", help="client id for the platformToken path")
    token.add_argument(
        "--platform-exchange-code",
        help="external provider exchange code for the platformToken body",
    )
    token.set_defaults(func=cmd_token)

    redeem = sub.add_parser(
        "redeem", parents=[common], help="call RedeemRealMoneyPurchases"
    )
    redeem.add_argument(
        "--store",
        default=DEFAULT_XBOX_STORE,
        help=(
            "appStore value (Xbox uses MicrosoftStore; XboxLiveStore is "
            f"rejected by the backend). Known: {', '.join(APP_STORES)}"
        ),
    )
    redeem.add_argument(
        "--receipt-id", action="append", help="receipt id to refresh (repeatable)"
    )
    redeem.add_argument(
        "--refresh-type",
        choices=sorted(ALLOWED_REFRESH_TYPES),
        default="ForceAll",
    )
    redeem.add_argument(
        "--verifier-mode",
        choices=["DefaultToConfig", "None"],
        default="DefaultToConfig",
        help="purchase verification mode; bypassing verification is not supported",
    )
    redeem.add_argument("--correlation-id", default="")
    redeem.add_argument("--profile", default="common_core")
    redeem.add_argument("--auth-type", choices=["xbl", "xbl_token", "xbl_xtoken"], default="xbl")
    redeem.add_argument("--platform-client", help="client id for the platformToken path")
    redeem.add_argument(
        "--platform-exchange-code",
        help="external provider exchange code for the platformToken body",
    )
    redeem.add_argument(
        "--auth-token", action="append", help="extra token to append to authTokens"
    )
    redeem.add_argument(
        "--no-platform-token", action="store_true", help="skip the platformToken call"
    )
    redeem.add_argument(
        "--no-xsts-fallback",
        dest="xsts_fallback",
        action="store_false",
        help="do not fall back to the raw XSTS token",
    )
    redeem.add_argument("--param", action="append", help="extra body key=value (repeatable)")
    redeem.add_argument("--check-profile", help="compare this profile before/after")
    redeem.add_argument("--save-response", help="write the response JSON to this path")
    redeem.add_argument("--dry-run", action="store_true", help="print the request only")
    redeem.add_argument("--yes", "-y", action="store_true", help="skip confirmation")
    redeem.add_argument("--show-body", action="store_true")
    redeem.set_defaults(func=cmd_redeem)

    return parser


def _fill_defaults(args: argparse.Namespace) -> None:
    defaults = {
        "session": None,
        "verbose": 0,
        "timeout": 30.0,
        "retries": 2,
        "json": False,
        "sandbox": DEFAULT_SANDBOX,
        "client": None,
        "auth_type": "xbl",
        "platform_client": None,
    }
    for key, value in defaults.items():
        if not hasattr(args, key):
            setattr(args, key, value)
    if getattr(args, "client", None) is None and args.command != "login":
        args.client = "launcher"


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    _fill_defaults(args)

    level = logging.DEBUG if args.verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
    )

    ctx = Context(args)
    try:
        ctx.store.warn_if_insecure()
        return int(args.func(ctx, args) or 0)
    except SafetyError as exc:
        print(f"Refused: {exc}", file=sys.stderr)
        return 2
    except AuthError as exc:
        print(f"Authentication error: {exc}", file=sys.stderr)
        return 3
    except HttpError as exc:
        print(f"HTTP {exc.status} from {exc.url}", file=sys.stderr)
        body = exc.body_text()
        if body:
            print(body[:2000], file=sys.stderr)
        return 4
    except XRedeemError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nInterrupted.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
