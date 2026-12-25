"""What can go wrong between any two steps of the desk: somebody acts, an answer is lost, a kill."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, cast

import httpx

from lab.fakes.web import InProcessTransport, Product

_WRITES = frozenset(
    {
        *("save", "save_rules", "next_release", "mark_delivered", "mark_failed"),
        *("roll_out", "roll_back"),
    }
)
"""What the desk does to its registry and to the bank."""


class Killed(BaseException):
    """The process is gone."""


@dataclass(slots=True)
class Faults:
    calls: list[str] = field(default_factory=list)
    """Everything that the desk asked of others or did there."""
    writes: list[str] = field(default_factory=list)
    """Reading changes nothing, so kills differ only by the last write before them."""
    kill_after: int | None = None
    """The number of the write that the desk does not outlive."""
    meanwhile: Callable[[str], None] | None = None
    """What others do between a call, which it gets the name of, and the next one."""
    lock: threading.RLock = field(default_factory=threading.RLock)
    """Each call to a database in memory is done as a whole, like a transaction."""

    def after_call(self, name: str, *, is_write: bool) -> None:
        self.calls.append(name)
        if self.meanwhile is not None:
            self.meanwhile(name)
        if is_write:
            self.writes.append(name)
            if len(self.writes) == self.kill_after:
                raise Killed(name)

    def at_call(self, number: int, act: Callable[[], object]) -> None:
        """Once, right after the call with this number, counted from now."""
        at = len(self.calls) + number

        def act_when_it_is_time(_: str) -> None:
            if len(self.calls) == at:
                self.meanwhile = None
                act()

        self.meanwhile = act_when_it_is_time


class FaultyTransport(httpx.BaseTransport):
    """The connection of the desk to one product. People have others."""

    def __init__(self, product: Product, faults: Faults) -> None:
        self._inner = InProcessTransport(product)
        self._name = product.name
        self._faults = faults
        self.is_down = False
        self.loses_answer: Callable[[], bool] = lambda: False
        """The mean one: it was done, and the desk does not know."""

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        if self.is_down:
            raise httpx.ConnectError(f"{self._name} is down")
        response = self._inner.handle_request(request)
        name = f"{self._name} {request.method} {request.url.path}"
        self._faults.after_call(name, is_write=request.method != "GET")
        if self.loses_answer():
            raise httpx.ReadTimeout("the answer got lost")
        return response


class _Faulty:
    def __init__(self, inner: object, faults: Faults) -> None:
        self._inner, self._faults = inner, faults

    def __getattr__(self, name: str) -> Any:
        method = getattr(self._inner, name)

        def call(*args: Any, **kwargs: Any) -> Any:
            with self._faults.lock:
                result = method(*args, **kwargs)
            self._faults.after_call(name, is_write=name in _WRITES)
            return result

        return call


def with_faults[T](inner: T, faults: Faults) -> T:
    """The same object, for the desk, which may not live to see what it has written."""
    return cast(T, _Faulty(inner, faults))
