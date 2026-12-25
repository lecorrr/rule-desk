"""The desk as a running program: loops in threads, the lock, standby and a clean stop."""

from __future__ import annotations

import itertools
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from harness import Harness, new_harness, rules
from samples import repository

from ruledesk.core.change import Stage
from ruledesk.desk import loops, service
from ruledesk.desk.loops import Loop, Round
from ruledesk.desk.service import Desk
from ruledesk.ports import StaleChangeError, UnavailableError


@pytest.fixture(autouse=True)
def _impatient(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service, "_STANDBY_SECONDS", 0.01)
    monkeypatch.setattr(service, "_LOCK_CHECK_SECONDS", 0.01)
    monkeypatch.setattr(loops, "_RETRY_SECONDS", 0.01)
    monkeypatch.setattr(loops, "_PAUSE_SECONDS", 0)


def wait_until(done: Callable[[], bool], what: str) -> None:
    deadline = time.monotonic() + 10
    while not done():
        assert time.monotonic() < deadline, f"waited in vain for {what}"
        time.sleep(0.002)


# --- one loop


def test_one_failure_does_not_hold_up_the_others(caplog: pytest.LogCaptureFixture) -> None:
    """Neither a bug nor a product that cannot answer for this one."""
    seen = []

    def follow(number: int) -> None:
        seen.append(number)
        if number == 1:
            raise ValueError("a bug")
        if number == 2:
            raise StaleChangeError("pull request 2 was saved by somebody else")
        if number == 3:
            raise UnavailableError("Bitbucket: 500")

    Round(follow).run([1, 2, 3, 4])
    assert seen == [1, 2, 3, 4]
    assert [(r.levelname, r.message) for r in caplog.records] == [
        ("ERROR", "pull request 1: failed, will be tried again"),
        ("WARNING", "pull request 3 has to wait: Bitbucket: 500"),
    ]


def test_a_pull_request_that_keeps_failing_is_a_problem(monkeypatch: pytest.MonkeyPatch) -> None:
    now, broken = 1_000.0, {5, 6}
    monkeypatch.setattr(loops, "monotonic", lambda: now)

    def follow(number: int) -> None:
        if number in broken:
            raise TimeoutError("the replay takes too long")

    found = Round(follow)
    found.run([4, 5, 6, 7])
    assert found.problems(60) == []
    now += 40
    broken.remove(6)
    found.run([4, 5, 6, 7])
    broken.add(6)
    now += 40
    found.run([4, 5, 6, 7])
    assert found.problems(60) == ["pull request 5 has failed for 80 s"], "6 worked in between"
    found.run([4, 6, 7])
    assert found.problems(60) == [], "it is not followed any more"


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


# --- the whole desk


@contextmanager
def at_work(desk: Desk) -> Iterator[Callable[[], BaseException | None]]:
    """Runs the desk like the program does. Gives a way to ask what it died of."""
    stop, died = threading.Event(), []

    def work() -> None:
        try:
            desk.run(stop)
        except Exception as error:  # noqa: BLE001 - the test wants to see what it was
            died.append(error)

    thread = threading.Thread(target=work)
    thread.start()
    try:
        yield lambda: died[0] if died else None
    finally:
        stop.set()
        thread.join(10)
        assert not thread.is_alive()


def test_a_change_goes_its_whole_way_while_the_desk_runs() -> None:
    """Nobody calls the loops here. Something wakes the desk, as a webhook does, and the loops wake
    each other."""
    harness = new_harness()

    def reaches(stage: Stage) -> None:
        harness.desk.wake()
        wait_until(lambda: _stage(harness, number) is stage, stage)

    with at_work(harness.desk):
        number = harness.propose(repository("2 000.00"))
        reaches(Stage.APPROVAL)
        harness.approve(number)
        reaches(Stage.APPROVED)
        wait_until(lambda: set(harness.builds(number).values()) == {"SUCCESSFUL"}, "both builds")
        harness.merge(number)
        reaches(Stage.TEST)
        wait_until(lambda: len(harness.test.switches()) == 2, "the rollout on test")
        harness.documents(harness.test)
        reaches(Stage.WATCH)
        harness.documents(harness.production, 50_000, 50_000, 50_000)
        harness.clock.forward(minutes=61)
        reaches(Stage.DONE)
        wait_until(lambda: harness.issue(number).status == "Завершено", "Jira")
        assert harness.desk.problems() == []


def _stage(harness: Harness, number: int) -> Stage | None:
    change = harness.registry.change(number)
    return change.stage if change else None


def test_a_second_desk_stands_by_until_the_first_is_gone() -> None:
    harness = new_harness()
    first = harness.desk
    harness.start_desk()
    second = harness.desk
    with at_work(second):
        with at_work(first):
            wait_until(lambda: service.ACTIVE._value.get() == 1, "an active desk")
            time.sleep(0.05)
            assert [first._is_active, second._is_active].count(True) == 1
        wait_until(lambda: second._is_active, "the second desk")
    assert not second._is_active


def test_a_desk_that_lost_its_lock_stops(monkeypatch: pytest.MonkeyPatch) -> None:
    """Another one may be at work already."""
    harness = new_harness()

    def lost() -> None:
        raise ConnectionError("the session was killed")

    with at_work(harness.desk) as death:
        wait_until(lambda: harness.desk._is_active, "an active desk")
        assert death() is None
        monkeypatch.setattr(harness.registry, "check", lost)
        wait_until(lambda: death() is not None, "the end of the desk")
        assert isinstance(death(), ConnectionError)
    assert not [t for t in threading.enumerate() if t.name in ("review", "deploy", "notify")]


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_a_loop_that_died_takes_the_desk_with_it() -> None:
    """Two loops of three look healthy from the outside. The supervisor has to start it again."""
    harness = new_harness()
    harness.faults.kill_after = 1
    with at_work(harness.desk) as death:
        harness.propose(repository("2 000.00"))
        harness.desk.wake()
        wait_until(lambda: death() is not None, "the end of the desk")
        assert "stopped working" in str(death())


def test_rules_that_came_past_the_desk_make_the_health_check_fail() -> None:
    harness = new_harness()
    with at_work(harness.desk):
        wait_until(lambda: harness.desk._is_active, "an active desk")
        assert harness.desk.problems() == []
        in_force = harness.production.in_force()
        assert in_force is not None
        harness.production.roll_out(99, rules("900 000.00"), in_force.digest, "хтось уночі")
        harness.desk.wake()
        wait_until(lambda: harness.desk.problems() != [], "a problem")
        assert "came past the desk" in harness.desk.problems()[0]


def test_a_loop_that_keeps_failing_makes_the_health_check_fail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = new_harness()
    with harness.down("Bitbucket"), at_work(harness.desk):
        wait_until(lambda: harness.desk._is_active, "an active desk")
        assert harness.desk.problems() == []
        later = time.monotonic() + 1000
        monkeypatch.setattr(loops, "monotonic", lambda: later)
        found = harness.desk.problems()
        assert any(problem.startswith("review has had no success for") for problem in found)
    assert harness.desk.problems() == [], "a desk that stands by is well"


def test_a_watch_that_cannot_be_judged_makes_the_health_check_fail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Nobody compares production with the forecast then, and nothing would roll bad rules back."""
    harness = new_harness()
    number = harness.propose(repository("2 000.00"))
    harness.advance(number, Stage.WATCH)
    harness.documents(harness.production, 50_000)

    def takes_too_long(_: Any) -> Any:
        raise TimeoutError("the replay")

    monkeypatch.setattr(harness.production, "replay", takes_too_long)
    with at_work(harness.desk):
        wait_until(lambda: harness.desk.deployer.round._failing_since != {}, "the first failure")
        assert harness.desk.problems() == []
        later = time.monotonic() + 1000
        monkeypatch.setattr(loops, "monotonic", lambda: later)
        found = harness.desk.problems()
        assert any(one.startswith(f"pull request {number} has failed for") for one in found)
