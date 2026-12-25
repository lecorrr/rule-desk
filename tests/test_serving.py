"""Webhooks, health and metrics over HTTP, on real sockets."""

from __future__ import annotations

import os
import signal
import socket

import httpx
import pytest

from ruledesk.serving import Address, HttpServer, ops_app, stop_on_signal

ANY_PORT = Address("127.0.0.1", 0)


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
        assert "python_info" in client.get("/metrics").text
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
