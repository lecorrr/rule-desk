"""JSON over HTTP, as far as the three Atlassian products speak it the same way."""

from __future__ import annotations

import json
from collections.abc import Iterator
from time import monotonic
from typing import Any

import httpx

from ruledesk.ports import RejectedError, UnavailableError

_LARGEST_ANSWER = 20_000_000
_LONGEST_ANSWER_SECONDS = 60
_TIMEOUT = httpx.Timeout(20, connect=5)
"""For each read. An answer that arrives in drops never runs into it."""


class Rest:
    """One product under one account."""

    def __init__(
        self, product: str, base_url: str, token: str, transport: httpx.BaseTransport | None = None
    ) -> None:
        self.product = product
        self.base_url = base_url.rstrip("/")
        self._client = httpx.Client(
            base_url=self.base_url,
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            timeout=_TIMEOUT,
            transport=transport,
        )

    def close(self) -> None:
        self._client.close()

    def text(self, method: str, path: str, body: Any = None, **params: Any) -> str:
        """The answer as text. Bytes that are no UTF-8 become replacement characters."""
        request = self._client.build_request(method, path, json=body, params=params or None)
        # Redirects are not followed: a token is meant for this address and no other.
        what = f"{self.product}: {method} {path}"
        try:
            answer = self._client.send(request, stream=True)
            try:
                content = _read(answer, what)
            finally:
                answer.close()
        except httpx.TransportError as error:
            raise UnavailableError(f"{what}: {type(error).__name__}: {error}") from error
        if answer.status_code >= 500 or answer.status_code == httpx.codes.TOO_MANY_REQUESTS:
            raise UnavailableError(f"{what}: {answer.status_code} {_reason(content)}")
        if not answer.is_success:
            raise RejectedError(
                f"{what}: {answer.status_code} {_reason(content)}", answer.status_code
            )
        return content

    def call(self, method: str, path: str, body: Any = None, **params: Any) -> Any:
        content = self.text(method, path, body, **params)
        if not content:
            return None
        try:
            return json.loads(content)
        except ValueError as error:
            # A login page or a proxy answered with 200.
            raise UnavailableError(
                f"{self.product}: {method} {path}: the answer is no JSON"
            ) from error

    def get(self, path: str, **params: Any) -> Any:
        return self.call("GET", path, **params)

    def find(self, path: str, **params: Any) -> Any | None:
        """The same, with None for what does not exist."""
        try:
            return self.get(path, **params)
        except RejectedError as error:
            if error.status == httpx.codes.NOT_FOUND:
                return None
            raise


def _read(answer: httpx.Response, what: str) -> str:
    content = bytearray()
    deadline = monotonic() + _LONGEST_ANSWER_SECONDS
    for piece in answer.iter_bytes():
        content += piece
        if len(content) > _LARGEST_ANSWER:
            raise RejectedError(f"{what}: the answer is over {_LARGEST_ANSWER} bytes", 413)
        if monotonic() > deadline:
            raise UnavailableError(
                f"{what}: no end of the answer within {_LONGEST_ANSWER_SECONDS} s"
            )
    return content.decode(errors="replace")


def _reason(content: str) -> str:
    """What went wrong. Each of the three products has its own fields for that."""
    try:
        body = json.loads(content)
    except ValueError:
        return ""
    return "; ".join(_messages(body))[:300] if isinstance(body, dict) else ""


def _messages(body: dict[str, Any]) -> Iterator[str]:
    errors = body.get("errors")
    if isinstance(errors, list):  # Bitbucket
        yield from (str(e.get("message")) for e in errors if isinstance(e, dict))
    if isinstance(errors, dict):  # Jira, by field
        yield from (f"{field}: {text}" for field, text in errors.items())
    yield from map(str, body.get("errorMessages") or ())  # Jira
    if body.get("message"):  # Confluence
        yield str(body["message"])
