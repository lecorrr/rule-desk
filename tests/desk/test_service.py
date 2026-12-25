"""The desk as a running program: loops in threads, the lock, standby and a clean stop."""

from __future__ import annotations

import itertools
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager

import pytest

from ruledesk.desk import loops
from ruledesk.desk.loops import Loop, for_each
from ruledesk.ports import StaleChangeError, UnavailableError


@pytest.fixture(autouse=True)
def _impatient(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(loops, "_RETRY_SECONDS", 0.01)
    monkeypatch.setattr(loops, "_PAUSE_SECONDS", 0)


def wait_until(done: Callable[[], bool], what: str) -> None:
    deadline = time.monotonic() + 10
    while not done():
        assert time.monotonic() < deadline, f"waited in vain for {what}"
        time.sleep(0.002)


# --- one loop


def test_one_failure_does_not_hold_up_the_others(caplog: pytest.LogCaptureFixture) -> None:
    seen = []

    def follow(number: int) -> None:
        seen.append(number)
        if number == 1:
            raise ValueError("a bug")
        if number == 2:
            raise StaleChangeError("pull request 2 was saved by somebody else")

    for_each([1, 2, 3], follow)
    assert seen == [1, 2, 3]
    assert [(r.levelname, r.message.split(",")[0]) for r in caplog.records] == [
        ("ERROR", "pull request 1: failed")
    ]


def test_an_unavailable_product_ends_the_run() -> None:
    seen = []

    def follow(number: int) -> None:
        seen.append(number)
        raise UnavailableError("Bitbucket: no answer")

    with pytest.raises(UnavailableError):
        for_each([1, 2, 3], follow)
    assert seen == [1]


@contextmanager
def running(loop: Loop) -> Iterator[None]:
    stop = threading.Event()
    thread = threading.Thread(target=loop.run, args=(stop,))
    thread.start()
    try:
        yield
    finally:
        stop.set()
        loop.wake()
        thread.join(5)
        assert not thread.is_alive()


def test_a_loop_runs_when_it_is_woken_and_not_before() -> None:
    times: list[float] = []
    loop = Loop("test", lambda: times.append(time.monotonic()), poll_seconds=3600)
    with running(loop):
        wait_until(lambda: len(times) == 1, "the first run")
        time.sleep(0.03)
        assert len(times) == 1
        loop.wake()
        wait_until(lambda: len(times) == 2, "the run after waking")


def test_what_happens_during_a_run_is_not_overlooked() -> None:
    """Somebody wakes the loop while it is busy with things as they were before."""
    begun, may_go_on, count = threading.Event(), threading.Event(), [0]

    def run_once() -> None:
        count[0] += 1
        begun.set()
        may_go_on.wait(5)

    loop = Loop("test", run_once, poll_seconds=3600)
    with running(loop):
        begun.wait(5)
        loop.wake()
        may_go_on.set()
        wait_until(lambda: count[0] == 2, "the second run")


def test_a_storm_of_webhooks_is_a_few_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(loops, "_PAUSE_SECONDS", 0.05)
    times: list[float] = []
    loop = Loop("test", lambda: times.append(time.monotonic()), poll_seconds=3600)
    with running(loop):
        until = time.monotonic() + 0.22
        while time.monotonic() < until:
            loop.wake()
        wait_until(lambda: time.monotonic() - times[-1] > 0.1, "the end of the storm")
    assert 3 <= len(times) <= 6
    assert min(after - before for before, after in itertools.pairwise(times)) >= 0.05


def test_an_urgent_run_is_followed_by_the_next_one_soon() -> None:
    urgent = iter([0.01, 0.01, None])
    times: list[float] = []

    def run_once() -> float | None:
        times.append(time.monotonic())
        return next(urgent)

    with running(Loop("test", run_once, poll_seconds=3600)):
        wait_until(lambda: len(times) == 3, "two more runs")
        time.sleep(0.05)
    assert len(times) == 3, "nothing is urgent any more"


def test_an_urgent_run_that_is_slow_leaves_the_database_some_rest() -> None:
    times: list[float] = []

    def run_once() -> float:
        times.append(time.monotonic())
        time.sleep(0.03)
        return 0.0

    with running(Loop("test", run_once, poll_seconds=3600)):
        wait_until(lambda: len(times) == 2, "the second run")
    assert times[1] - times[0] >= 0.3


@pytest.mark.parametrize("error", [UnavailableError("no answer"), AttributeError("a bug")])
def test_a_run_that_failed_is_tried_again_soon(error: Exception) -> None:
    failures = iter([error, error])
    runs = []

    def run_once() -> None:
        runs.append(1)
        for failure in failures:
            raise failure

    with running(Loop("test", run_once, poll_seconds=3600)):
        wait_until(lambda: len(runs) == 3, "the third try")
