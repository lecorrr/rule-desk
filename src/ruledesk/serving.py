"""HTTP for the little that others ask of these programs. Each app is served by its own thread."""

from __future__ import annotations

import asyncio
import logging
import signal
import socket
import threading
from collections.abc import Callable
from types import FrameType, TracebackType
from typing import NamedTuple, Self

import uvicorn
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route
from uvicorn.protocols.http.h11_impl import H11Protocol, RequestResponseCycle

log = logging.getLogger(__name__)

_LAST_ANSWERS_SECONDS = 5
_MOST_CONNECTIONS = 100
_LONGEST_SILENCE_SECONDS = 10.0


class Address(NamedTuple):
    host: str
    port: int


def ops_app(problems: Callable[[], list[str]]) -> Starlette:
    """Metrics, and whether the program is well.

    For alerts and not for restarts: a product that is unavailable makes the desk unwell too, and a
    restart would not bring it back.
    """

    def healthz(_: Request) -> Response:
        found = problems()
        return JSONResponse({"problems": found}, status_code=503 if found else 200)

    def metrics(_: Request) -> Response:
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    return Starlette(routes=[Route("/healthz", healthz), Route("/metrics", metrics)])


def stop_on_signal() -> threading.Event:
    """Gets set by SIGTERM and SIGINT. A second one ends the program at once."""
    stop = threading.Event()

    def on_signal(number: int, _: FrameType | None) -> None:
        signal.signal(number, signal.SIG_DFL)
        # The main thread may hold the lock inside the event right now, and would wait for itself.
        threading.Thread(target=stop.set, name="stop").start()

    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, on_signal)
    return stop


class _Connection(H11Protocol):
    """Uvicorn looks at its limit when a request has come. A connection that never sends one would
    stay open, and the program needs its file descriptors for the database too."""

    def connection_made(self, transport: asyncio.Transport) -> None:  # type: ignore[override]  # as in uvicorn
        super().connection_made(transport)
        if len(self.connections) > 2 * _MOST_CONNECTIONS:
            transport.abort()
        else:
            self._look_again()

    def _look_again(self) -> None:
        self.loop.call_later(_LONGEST_SILENCE_SECONDS, self._close_if_silent, self.cycle)

    def _close_if_silent(self, last_request: RequestResponseCycle | None) -> None:
        if self.transport.is_closing():
            return
        # What a request does for so long is up to the app.
        is_silent = last_request is None or last_request.response_complete
        if self.cycle is last_request and is_silent:
            self.timeout_keep_alive_handler()
        else:
            self._look_again()


class HttpServer:
    """An app that answers for as long as the `with` block lasts."""

    def __init__(self, name: str, app: Starlette, address: Address) -> None:
        # Here and not in the thread: an address that is taken stops the program at its start.
        self._socket = socket.create_server(address)
        self.address = Address(*self._socket.getsockname()[:2])
        config = uvicorn.Config(
            app,
            http=_Connection,
            lifespan="off",
            log_config=None,
            access_log=False,
            server_header=False,
            limit_concurrency=_MOST_CONNECTIONS,
            backlog=_MOST_CONNECTIONS,  # so many are accepted before anything looks at one
            timeout_graceful_shutdown=_LAST_ANSWERS_SECONDS,
        )
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(
            target=self._server.run, args=([self._socket],), name=name, daemon=True
        )

    @property
    def is_alive(self) -> bool:
        return self._thread.is_alive()

    def __enter__(self) -> Self:
        self._thread.start()
        log.info("%s at http://%s:%d", self._thread.name, *self.address)
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        self._server.should_exit = True
        self._thread.join(2 * _LAST_ANSWERS_SECONDS)
        self._socket.close()
