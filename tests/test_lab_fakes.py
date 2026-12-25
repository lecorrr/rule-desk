"""The fakes as people see them in a browser, and what a restart must not change."""

from __future__ import annotations

import socket

import pytest

from lab.fakes.webhooks import WebhookQueue

# --- webhooks


def test_a_webhook_is_lost_when_too_many_wait(caplog: pytest.LogCaptureFixture) -> None:
    """Jira drops them too, and the desk has to live with that."""
    with socket.create_server(("127.0.0.1", 0)) as server:
        url = f"http://127.0.0.1:{server.getsockname()[1]}/"
        send = WebhookQueue(size=1)
        send(url, {}, b"1")
        with server.accept()[0]:  # it waits for the answer to the first
            send(url, {}, b"2")
            send(url, {}, b"3")
            assert caplog.messages == [f"webhook to {url} is lost: 1 are waiting already"]
    send.close()
