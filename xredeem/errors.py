"""Exception types used across the tool."""

from __future__ import annotations

from typing import Any, Optional


class XRedeemError(Exception):
    """Base class for every error this tool raises on purpose."""


class SafetyError(XRedeemError):
    """Raised when a request would cross one of the tool's safety rails."""


class AuthError(XRedeemError):
    """Authentication or token exchange failed."""


class ApiError(XRedeemError):
    """An API answered with an error payload we could not otherwise classify."""


class HttpError(XRedeemError):
    """Non-2xx HTTP response.

    Kept separate from ApiError so callers can inspect the status code and the
    raw body (Epic returns useful JSON on 4xx).
    """

    def __init__(
        self,
        status: int,
        method: str,
        url: str,
        body: bytes = b"",
        headers: Optional[dict[str, str]] = None,
    ) -> None:
        self.status = status
        self.method = method
        self.url = url
        self.body = body
        self.headers = headers or {}
        super().__init__(f"{method} {url} -> HTTP {status}: {self.body_text()[:300]}")

    def body_text(self) -> str:
        return self.body.decode("utf-8", "replace")

    def json(self) -> Any:
        import json

        try:
            return json.loads(self.body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return None
