"""Tiny HTTP layer on top of urllib.

Deliberately dependency-free so the tool runs from a bare checkout. The
Transport is injectable, which is what the unit tests use instead of mocking
sockets.
"""

from __future__ import annotations

import base64
import json
import logging
import random
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Optional

from .errors import HttpError

log = logging.getLogger("xredeem.http")

USER_AGENT = "xbox-fort-redeem/0.1 (research prototype)"

RETRY_STATUSES = {429, 500, 502, 503, 504}


@dataclass
class Response:
    status: int
    headers: Mapping[str, str] = field(default_factory=dict)
    body: bytes = b""

    def json(self) -> Any:
        text = self.body.decode("utf-8", "replace")
        if not text.strip():
            return None
        return json.loads(text)

    def text(self) -> str:
        return self.body.decode("utf-8", "replace")

    def ok(self) -> bool:
        return 200 <= self.status < 300


class Transport:
    """Performs requests, retrying transient failures.

    ``opener`` is a callable accepting a ``urllib.request.Request`` and
    returning an object with ``status``, ``headers`` and ``read()``. Tests pass
    their own; production uses ``urllib.request.urlopen``.
    """

    def __init__(
        self,
        timeout: float = 30.0,
        retries: int = 2,
        backoff: float = 1.0,
        opener: Optional[Callable[[urllib.request.Request], Any]] = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.timeout = timeout
        self.retries = max(0, retries)
        self.backoff = backoff
        self._opener = opener or (lambda req: urllib.request.urlopen(req, timeout=timeout))
        self._sleep = sleep

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Optional[Mapping[str, str]] = None,
        json_body: Any = None,
        form: Optional[Mapping[str, str]] = None,
        basic_auth: Optional[tuple[str, str]] = None,
    ) -> Response:
        request_headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if headers:
            request_headers.update(headers)

        data: Optional[bytes] = None
        if form is not None:
            data = urllib.parse.urlencode(form).encode("utf-8")
            request_headers.setdefault(
                "Content-Type", "application/x-www-form-urlencoded"
            )
        elif json_body is not None:
            data = json.dumps(json_body).encode("utf-8")
            request_headers.setdefault("Content-Type", "application/json")

        if basic_auth is not None:
            raw = f"{basic_auth[0]}:{basic_auth[1]}".encode("utf-8")
            request_headers["Authorization"] = (
                "Basic " + base64.b64encode(raw).decode("ascii")
            )

        last_error: Optional[Exception] = None
        for attempt in range(self.retries + 1):
            req = urllib.request.Request(
                url, data=data, headers=request_headers, method=method.upper()
            )
            try:
                with self._opener(req) as raw_response:
                    status = int(getattr(raw_response, "status", 200))
                    body = raw_response.read()
                    response_headers = dict(getattr(raw_response, "headers", {}) or {})
                response = Response(status, response_headers, body)
                if response.ok():
                    return response
                raise HttpError(status, method, url, body, response_headers)
            except HttpError as exc:
                last_error = exc
                if exc.status not in RETRY_STATUSES or attempt >= self.retries:
                    raise
                wait = self._retry_delay(exc.headers, attempt)
            except urllib.error.HTTPError as exc:
                body = exc.read()
                last_error = HttpError(exc.code, method, url, body, dict(exc.headers or {}))
                if exc.code not in RETRY_STATUSES or attempt >= self.retries:
                    raise last_error from exc
                wait = self._retry_delay(dict(exc.headers or {}), attempt)
            except urllib.error.URLError as exc:
                last_error = exc
                if attempt >= self.retries:
                    raise
                wait = self._retry_delay({}, attempt)
            log.warning(
                "%s %s failed (%s); retrying in %.1fs",
                method,
                url,
                last_error,
                wait,
            )
            self._sleep(wait)

        # Unreachable, but keeps type checkers quiet.
        assert last_error is not None
        raise last_error

    def _retry_delay(self, headers: Mapping[str, str], attempt: int) -> float:
        retry_after = headers.get("Retry-After") or headers.get("retry-after")
        if retry_after:
            try:
                return min(30.0, float(retry_after))
            except ValueError:
                pass
        return self.backoff * (2**attempt) + random.uniform(0, 0.25)
