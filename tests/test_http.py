from __future__ import annotations

import io
import unittest
import urllib.error

from xredeem.errors import HttpError
from xredeem.http import Transport


class Raw:
    def __init__(self, status: int, body: bytes, headers: dict | None = None) -> None:
        self.status = status
        self._body = body
        self.headers = headers or {}

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> "Raw":
        return self

    def __exit__(self, *exc_info: object) -> bool:
        return False


class SequenceOpener:
    def __init__(self, outcomes: list) -> None:
        self.outcomes = list(outcomes)
        self.requests: list = []

    def __call__(self, request):
        self.requests.append(request)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class TransportTests(unittest.TestCase):
    def test_retries_server_errors_then_succeeds(self) -> None:
        sleeps: list[float] = []
        opener = SequenceOpener(
            [Raw(503, b"busy", {"Retry-After": "0"}), Raw(200, b'{"ok": true}')]
        )
        transport = Transport(
            opener=opener, retries=1, backoff=0, sleep=sleeps.append
        )
        response = transport.request("GET", "https://example.invalid/x")
        self.assertEqual(response.status, 200)
        self.assertEqual(response.json(), {"ok": True})
        self.assertEqual(len(opener.requests), 2)

    def test_client_error_is_not_retried(self) -> None:
        opener = SequenceOpener([Raw(404, b'{"error": "nope"}')])
        transport = Transport(opener=opener, retries=3, sleep=lambda _: None)
        with self.assertRaises(HttpError) as context:
            transport.request("GET", "https://example.invalid/x")
        self.assertEqual(context.exception.status, 404)
        self.assertEqual(context.exception.json(), {"error": "nope"})
        self.assertEqual(len(opener.requests), 1)

    def test_urllib_httperror_is_converted(self) -> None:
        exc = urllib.error.HTTPError(
            "https://example.invalid/x",
            400,
            "Bad Request",
            {},
            io.BytesIO(b'{"error": "bad"}'),
        )
        opener = SequenceOpener([exc])
        transport = Transport(opener=opener, retries=0)
        with self.assertRaises(HttpError) as context:
            transport.request("POST", "https://example.invalid/x")
        self.assertEqual(context.exception.status, 400)
        self.assertEqual(context.exception.json(), {"error": "bad"})

    def test_json_and_basic_auth_headers(self) -> None:
        opener = SequenceOpener([Raw(200, b"{}")])
        Transport(opener=opener).request(
            "POST",
            "https://example.invalid/x",
            json_body={"a": 1},
            basic_auth=("id", "secret"),
        )
        request = opener.requests[0]
        self.assertEqual(request.get_header("Content-type"), "application/json")
        self.assertEqual(
            request.get_header("Authorization"), "Basic aWQ6c2VjcmV0"
        )
        self.assertEqual(request.data, b'{"a": 1}')

    def test_form_encoding(self) -> None:
        opener = SequenceOpener([Raw(200, b"{}")])
        Transport(opener=opener).request(
            "POST", "https://example.invalid/x", form={"a": "b c"}
        )
        self.assertEqual(opener.requests[0].data, b"a=b+c")


if __name__ == "__main__":
    unittest.main()
