"""Webhooks as the products send them: signed, in the background, and lost when nobody listens."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import queue
import threading
from contextlib import suppress
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Webhook:
    id: int
    name: str
    url: str
    events: tuple[str, ...]
    secret: str
    has_body: bool


class Sender(Protocol):
    def __call__(self, url: str, headers: dict[str, str], body: bytes) -> None: ...


class Webhooks:
    def __init__(self, sender: Sender) -> None:
        self.registered: dict[int, Webhook] = {}
        self._sender = sender

    def put(
        self, settings: Any, number: str = "", *, secret: str, has_body: bool = True
    ) -> Webhook:
        """A new webhook, or other settings for the one with this number."""
        id_ = int(number) if number else max(self.registered, default=0) + 1
        events = tuple(settings["events"])
        webhook = Webhook(id_, settings["name"], settings["url"], events, secret, has_body)
        self.registered[id_] = webhook
        return webhook

    def send(self, event: str, payload: Any) -> None:
        content = json.dumps(payload, ensure_ascii=False).encode()
        for webhook in self.registered.values():
            if event not in webhook.events:
                continue
            body = content if webhook.has_body else b""
            headers = {"Content-Type": "application/json", "X-Event-Key": event}
            if webhook.secret:
                signature = hmac.new(webhook.secret.encode(), body, hashlib.sha256).hexdigest()
                headers["X-Hub-Signature"] = f"sha256={signature}"
            self._sender(webhook.url, headers, body)


def discard(url: str, headers: dict[str, str], body: bytes) -> None:
    """For tests that need no webhooks."""


class WebhookQueue:
    """Sends in the background, one after another. What fails is not sent again."""

    def __init__(self, size: int = 10_000) -> None:
        self._waiting: queue.Queue[tuple[str, dict[str, str], bytes]] = queue.Queue(maxsize=size)
        self._client = httpx.Client(timeout=5)
        self._thread = threading.Thread(target=self._run, name="webhooks", daemon=True)
        self._thread.start()

    def __call__(self, url: str, headers: dict[str, str], body: bytes) -> None:
        try:
            self._waiting.put_nowait((url, headers, body))
        except queue.Full:
            log.warning("webhook to %s is lost: %d are waiting already", url, self._waiting.maxsize)

    def close(self) -> None:
        """What still waits is lost, as with the products."""
        self._waiting.shutdown(immediate=True)
        self._thread.join()
        self._client.close()

    def _run(self) -> None:
        with suppress(queue.ShutDown):
            while True:
                url, headers, body = self._waiting.get()
                try:
                    self._client.post(url, headers=headers, content=body)
                except httpx.HTTPError as error:
                    log.warning("webhook to %s is lost: %r", url, error)
