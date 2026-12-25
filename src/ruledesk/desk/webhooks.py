"""Webhooks from Jira and Bitbucket. They wake the desk, and nothing more is believed of them.

A webhook can get lost, come twice, or come late. So the desk does not even read which pull request
or issue it is about, and asks the products what is true. The signature keeps strangers from making
the desk work.
"""

from __future__ import annotations

import asyncio
import hmac
from collections.abc import Awaitable, Callable, Mapping

from prometheus_client import Counter
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

RECEIVED = Counter("rule_desk_webhooks_total", "Webhooks that came in.", ["product", "status"])

_LARGEST_BODY = 1_000_000
_LONGEST_READ_SECONDS = 10


def webhooks_app(secrets: Mapping[str, str], wake: Callable[[], None]) -> Starlette:
    """`/webhooks/<product>` for each product with its secret."""
    for product, secret in secrets.items():
        if not secret:
            raise ValueError(f"webhooks of {product} would be believed without a secret")
    return Starlette(
        routes=[
            Route(
                f"/webhooks/{product}",
                _receiver(product, secret.encode(), wake),
                methods=["POST"],
            )
            for product, secret in secrets.items()
        ]
    )


def _receiver(
    product: str, secret: bytes, wake: Callable[[], None]
) -> Callable[[Request], Awaitable[Response]]:
    async def receive(request: Request) -> Response:
        try:
            async with asyncio.timeout(_LONGEST_READ_SECONDS):
                signature = await _signature(request, secret)
        except TimeoutError:
            status = 408
        else:
            status = 413 if signature is None else 401
            # Bytes, because a header may hold what text cannot be compared by.
            given = request.headers.get("x-hub-signature", "").encode("latin-1")
            if signature is not None and hmac.compare_digest(given, signature):
                wake()
                status = 204
        RECEIVED.labels(product, str(status)).inc()
        return Response(status_code=status)

    return receive


async def _signature(request: Request, secret: bytes) -> bytes | None:
    """What the signature of this body has to be. None: the body is too large."""
    digest = hmac.new(secret, digestmod="sha256")
    size = 0
    async for piece in request.stream():
        size += len(piece)
        if size > _LARGEST_BODY:
            return None
        digest.update(piece)
    return b"sha256=" + digest.hexdigest().encode()
