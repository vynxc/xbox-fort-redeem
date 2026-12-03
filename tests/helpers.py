from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Optional


@dataclass
class Call:
    method: str
    url: str
    headers: dict[str, str] = field(default_factory=dict)
    json_body: Any = None
    form: Optional[dict[str, str]] = None
    basic_auth: Optional[tuple[str, str]] = None


class FakeTransport:
    """Stands in for xredeem.http.Transport in tests."""

    def __init__(self, responses: Optional[list[Any]] = None) -> None:
        self.responses = list(responses or [])
        self.calls: list[Call] = []

    def request(self, method: str, url: str, **kwargs: Any) -> Any:
        self.calls.append(
            Call(
                method=method,
                url=url,
                headers=dict(kwargs.get("headers") or {}),
                json_body=kwargs.get("json_body"),
                form=dict(kwargs.get("form") or {}) or None,
                basic_auth=kwargs.get("basic_auth"),
            )
        )
        if not self.responses:
            raise AssertionError(f"unexpected request: {method} {url}")
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        if callable(response):
            return response(method, url, kwargs)
        return response


def json_response(data: Any, status: int = 200) -> Any:
    from xredeem.http import Response

    return Response(status=status, headers={}, body=json.dumps(data).encode())


def text_response(text: str, status: int = 200) -> Any:
    from xredeem.http import Response

    return Response(status=status, headers={}, body=text.encode())
