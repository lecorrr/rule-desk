"""Webhooks, health and metrics over HTTP, on real sockets."""

from __future__ import annotations

import hashlib
import hmac
import os
import signal
import socket
from collections.abc import Iterator
from contextlib import ExitStack
from time import monotonic

import httpx
import pytest

from ruledesk.desk.webhooks import webhooks_app
from ruledesk.serving import Address, HttpServer, ops_app, stop_on_signal

SECRET = "correct horse battery staple"
ANY_PORT = Address("127.0.0.1", 0)
BODY = '{"eventKey": "pr:merged", "title": "Підняти ліміт"}'.encode()


def signed(body: bytes, secret: str = SECRET) -> dict[str, str]:
    digest = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return {"X-Hub-Signature": f"sha256={digest}"}


class Receiver:
    """A client for the address of the webhooks, and how often one of them woke the desk."""

    def __init__(self, address: Address) -> None:
        self.wakes = 0
        self.client = httpx.Client(base_url=f"http://{address.host}:{address.port}", timeout=5)

    def post(self, path: str, body: bytes, **headers: str) -> int:
        named = {name.replace("_", "-"): value for name, value in headers.items()}
        return self.client.post(path, content=body, headers=named).status_code


@pytest.fixture
def receiver() -> Iterator[Receiver]:
    def wake() -> None:
        found.wakes += 1

    secrets = {"bitbucket": SECRET, "jira": "another secret"}
    with HttpServer("webhooks", webhooks_app(secrets, wake), ANY_PORT) as served:
        found = Receiver(served.address)
        yield found
        found.client.close()


def test_a_signed_webhook_wakes_the_desk(receiver: Receiver) -> None:
    assert receiver.post("/webhooks/bitbucket", BODY, **signed(BODY)) == 204
    assert receiver.wakes == 1


def test_jira_signs_an_empty_body_too(receiver: Receiver) -> None:
    assert receiver.post("/webhooks/jira", b"", **signed(b"", "another secret")) == 204
    assert receiver.wakes == 1


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"X-Hub-Signature": ""},
        {"X-Hub-Signature": "sha256="},
        {"X-Hub-Signature": hmac.new(SECRET.encode(), BODY, hashlib.sha256).hexdigest()},
        signed(BODY + b" "),
        signed(BODY, "another secret"),
        {"X-Hub-Signature": "sha256=\u00e9"},
    ],
    ids=["none", "empty", "no digest", "no algorithm", "other body", "secret of jira", "no text"],
)
def test_a_webhook_without_the_right_signature_does_nothing(
    receiver: Receiver, headers: dict[str, str]
) -> None:
    raw = [(name.encode(), value.encode("latin-1")) for name, value in headers.items()]
    answer = receiver.client.post("/webhooks/bitbucket", content=BODY, headers=raw)
    assert (answer.status_code, answer.content, receiver.wakes) == (401, b"", 0)


def test_a_body_that_never_ends_is_not_read_to_its_end(receiver: Receiver) -> None:
    body = b"x" * 1_000_001
    assert receiver.post("/webhooks/bitbucket", body, **signed(body)) == 413
    just_right = body[1:]
    assert receiver.post("/webhooks/bitbucket", just_right, **signed(just_right)) == 204
    assert receiver.wakes == 1


def test_a_body_that_comes_too_slowly_is_given_up(
    receiver: Receiver, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("ruledesk.desk.webhooks._LONGEST_READ_SECONDS", 0.05)
    address = receiver.client.base_url
    with socket.create_connection((address.host, address.port or 80), timeout=5) as slow:
        slow.sendall(b"POST /webhooks/jira HTTP/1.1\r\nHost: x\r\nContent-Length: 9\r\n\r\nabc")
        assert b" 408 " in slow.recv(1_000)
    assert receiver.wakes == 0


def test_more_connections_than_it_can_hold_are_sent_away(receiver: Receiver) -> None:
    """Each of them begins a webhook and never comes to its end."""
    address = receiver.client.base_url
    with ExitStack() as held:
        for _ in range(100):
            one = socket.create_connection((address.host, address.port or 80), timeout=5)
            held.enter_context(one).sendall(b"POST /webhooks/jira HTTP/1.1\r\nHost: x\r\n")
        assert receiver.post("/webhooks/bitbucket", BODY, **signed(BODY)) == 503
    assert receiver.wakes == 0
    until = monotonic() + 5
    while receiver.post("/webhooks/bitbucket", BODY, **signed(BODY)) != 204:
        assert monotonic() < until, "they are gone, and still nobody gets in"
    assert receiver.wakes == 1


@pytest.mark.parametrize(
    "said",
    [
        b"",
        b"POST /webhooks/jira HTTP/1.1\r\nHost: x\r\n",
        # one that got its answer, and then begins another one
        b"GET /nothing HTTP/1.1\r\nHost: x\r\n\r\nPOST /webhooks/jira HTTP/1.1\r\n",
    ],
)
def test_a_connection_that_sends_no_request_is_closed(
    receiver: Receiver, monkeypatch: pytest.MonkeyPatch, said: bytes
) -> None:
    monkeypatch.setattr("ruledesk.serving._LONGEST_SILENCE_SECONDS", 0.05)
    address = receiver.client.base_url
    with socket.create_connection((address.host, address.port or 80), timeout=5) as silent:
        silent.sendall(said)
        while silent.recv(1_000):
            pass


def test_connections_are_not_held_without_a_limit(receiver: Receiver) -> None:
    """The desk needs its file descriptors for the database and the products too."""
    address = receiver.client.base_url
    with ExitStack() as held:
        for _ in range(200):
            held.enter_context(
                socket.create_connection((address.host, address.port or 80), timeout=5)
            )
        one_more = held.enter_context(
            socket.create_connection((address.host, address.port or 80), timeout=5)
        )
        assert one_more.recv(1) == b"", "it was closed at once"


def test_no_other_address_answers(receiver: Receiver) -> None:
    assert receiver.client.get("/webhooks/bitbucket").status_code == 405
    assert receiver.post("/webhooks/confluence", BODY, **signed(BODY)) == 404
    assert receiver.client.get("/metrics").status_code == 404


def test_webhooks_without_a_secret_are_refused_at_the_start() -> None:
    with pytest.raises(ValueError, match="jira would be believed without a secret"):
        webhooks_app({"bitbucket": SECRET, "jira": ""}, wake=lambda: None)


def test_health_and_metrics() -> None:
    problems: list[str] = []
    with (
        HttpServer("ops", ops_app(lambda: problems), ANY_PORT) as served,
        httpx.Client(base_url=f"http://127.0.0.1:{served.address.port}", timeout=5) as client,
    ):
        assert (client.get("/healthz").status_code, client.get("/healthz").json()) == (
            200,
            {"problems": []},
        )
        problems.append("deploy has had no success for 400 s")
        assert (client.get("/healthz").status_code, client.get("/healthz").json()) == (
            503,
            {"problems": problems},
        )
        assert "rule_desk_webhooks_total" in client.get("/metrics").text
        assert served.is_alive
    assert not served.is_alive


def test_an_address_that_is_taken_stops_the_program_at_its_start() -> None:
    with socket.create_server(("127.0.0.1", 0)) as taken, pytest.raises(OSError, match="in use"):
        HttpServer("ops", ops_app(list), Address(*taken.getsockname()))


def test_a_signal_asks_the_program_to_stop() -> None:
    before = {number: signal.getsignal(number) for number in (signal.SIGTERM, signal.SIGINT)}
    try:
        stop = stop_on_signal()
        assert not stop.is_set()
        os.kill(os.getpid(), signal.SIGTERM)
        assert stop.wait(5)
        assert signal.getsignal(signal.SIGTERM) is signal.SIG_DFL
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)
