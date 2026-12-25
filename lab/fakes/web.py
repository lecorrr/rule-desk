"""Routes and an HTTP server for the fakes. Tests call the routes without a network."""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from email.parser import BytesParser
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qsl, unquote, urlsplit

import httpx

from lab.fakes.webhooks import Sender, Webhooks, discard

type Values = Mapping[str, str]


@dataclass(frozen=True, slots=True)
class Request:
    method: str
    path: str
    query: Values
    body: bytes = b""
    content_type: str = ""
    user: str = ""
    """The account behind the token, or the person chosen in the browser."""
    host: str = ""
    target: str = ""
    """The path with its query, as it was asked for."""

    def json(self) -> Any:
        return json.loads(self.body) if self.body else {}

    def form(self) -> dict[str, str]:
        if not self.content_type.startswith("multipart/"):
            return dict(parse_qsl(self.body.decode()))
        head = f"Content-Type: {self.content_type}\r\n\r\n".encode()
        parts = BytesParser().parsebytes(head + self.body).walk()
        return {
            str(part.get_param("name", header="content-disposition")): _text(part)
            for part in parts
            if not part.is_multipart()
        }


def _text(part: Any) -> str:
    return str(part.get_payload(decode=True).decode())


@dataclass(frozen=True, slots=True)
class Response:
    body: Any = None
    status: int = 200
    content_type: str = "application/json"
    headers: Values = field(default_factory=dict)

    @property
    def content(self) -> bytes:
        if self.body is None:
            return b""
        if self.content_type == "application/json":
            return json.dumps(self.body, ensure_ascii=False).encode()
        return str(self.body).encode()


class ApiError(Exception):
    """The product refuses a request. `details` go into the body beside the message."""

    def __init__(self, status: int, message: str, **details: Any) -> None:
        super().__init__(message)
        self.status = status
        self.details = details


type Endpoint = Callable[..., Any]


class Product:
    """One of the three. A route is a method, a pattern and a function: the named groups of the
    pattern become its arguments."""

    name = ""
    port = 0
    administrator = "admin"
    stored: tuple[str, ...] = ()
    """The attributes that hold what people and programs have put in."""
    last_id = 0

    def __init__(self, tokens: Values, sender: Sender = discard) -> None:
        self._users = {token: login for login, token in tokens.items()}
        self.logins = list(tokens)
        self.webhooks = Webhooks(sender)
        self.lock = threading.RLock()
        self.public_port = self.port
        """Where people reach it: Compose may publish it at another port than its own."""
        self.on_change: Callable[[], None] = lambda: None
        """Called after every request that may have changed something."""
        self._routes: list[tuple[str, re.Pattern[str], Endpoint]] = []

    def new_id(self) -> int:
        self.last_id += 1
        return self.last_id

    def state(self) -> dict[str, Any]:
        """Everything that has to survive a restart."""
        stored = {name: getattr(self, name) for name in ("last_id", *self.stored)}
        return stored | {"webhooks": self.webhooks.registered}

    def restore(self, state: Mapping[str, Any]) -> None:
        for name in ("last_id", *self.stored):
            setattr(self, name, state[name])
        self.webhooks.registered = state["webhooks"]

    def route(self, method: str, pattern: str, endpoint: Endpoint) -> None:
        self._routes.append((method, re.compile(pattern), endpoint))

    def route_for_admin(self, method: str, pattern: str, endpoint: Endpoint) -> None:
        def checked(request: Request, **values: str) -> Any:
            if request.user != self.administrator:
                raise ApiError(403, f"{request.user} is not permitted to do this")
            return endpoint(request, **values)

        self.route(method, pattern, checked)

    def error_body(self, error: ApiError) -> Any:
        """The body in which this product says what went wrong."""
        raise NotImplementedError

    def user_of(self, authorization: str, cookie: str) -> str:
        if authorization.startswith("Bearer "):
            return self._users.get(authorization.removeprefix("Bearer "), "")
        chosen = SimpleCookie(cookie).get("user")
        return chosen.value if chosen is not None and chosen.value in self.logins else ""

    def handle(self, request: Request) -> Response:
        with self.lock:
            try:
                response = self._respond(request)
            except ApiError as error:
                response = Response(self.error_body(error), error.status)
            if request.method != "GET":
                self.on_change()
            return response

    def _respond(self, request: Request) -> Response:
        if request.path.startswith("/rest/") and not request.user:
            raise ApiError(401, "Authentication is needed")
        for method, pattern, endpoint in self._routes:
            match = pattern.fullmatch(request.path)
            if match is not None and method == request.method:
                values = {name: unquote(value) for name, value in match.groupdict().items()}
                found = endpoint(request, **values)
                return found if isinstance(found, Response) else Response(found)
        raise ApiError(404, f"There is nothing at {request.path}")


def _request_to(
    product: Product, method: str, url: str, headers: Mapping[str, str], body: bytes
) -> Request:
    parts = urlsplit(url)
    return Request(
        method=method,
        path=parts.path,
        query=dict(parse_qsl(parts.query)),
        body=body,
        content_type=headers.get("content-type", ""),
        user=product.user_of(headers.get("authorization", ""), headers.get("cookie", "")),
        host=headers.get("host", ""),
        target=url,
    )


class InProcessTransport(httpx.BaseTransport):
    """For a client that talks to a fake in the same process."""

    def __init__(self, product: Product) -> None:
        self._product = product

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        body = request.read()
        url = request.url.raw_path.decode()
        response = self._product.handle(
            _request_to(self._product, request.method, url, request.headers, body)
        )
        return httpx.Response(
            response.status,
            headers={"Content-Type": response.content_type, **response.headers},
            content=response.content,
        )


def serve(product: Product, address: str, port: int) -> ThreadingHTTPServer:
    """Starts a server in the background."""

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = 60

        def _handle(self) -> None:
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            headers = {name.lower(): value for name, value in self.headers.items()}
            request = _request_to(product, self.command, self.path, headers, body)
            response = product.handle(request)
            self.send_response(response.status)
            for name, value in response.headers.items():
                self.send_header(name, value)
            if response.status != 204:
                self.send_header("Content-Type", f"{response.content_type}; charset=utf-8")
                self.send_header("Content-Length", str(len(response.content)))
            self.end_headers()
            self.wfile.write(response.content)

        do_GET = do_POST = do_PUT = do_DELETE = _handle  # noqa: N815 - names of the library

        def log_message(self, format: str, *args: Any) -> None:
            """Nothing: the desk's own log says what it does."""

    server = ThreadingHTTPServer((address, port), Handler)
    server.daemon_threads = True
    # It looks this often whether it has been told to stop.
    threading.Thread(
        target=server.serve_forever, args=(0.05,), name=product.name, daemon=True
    ).start()
    return server
