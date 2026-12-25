"""The loop of the engine, without a database."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace

import oracledb
import pytest
from samples import rule, rule_set

from ruledesk.core.model import RuleSet
from ruledesk.engine.batch import Outcome, Work
from ruledesk.engine.loop import Engine
from ruledesk.engine.store import Claim, EngineStore


def _database_error(code: int, message: str) -> oracledb.DatabaseError:
    class Said(SimpleNamespace):
        def __str__(self) -> str:
            return f"ORA-{code:05}: {message}"

    return oracledb.DatabaseError(Said(code=code))


class _Failing(EngineStore):
    def __init__(self, code: int, message: str = "no") -> None:
        self._code, self._message = code, message

    @contextmanager
    def work(self, client_code: str, limit: int, *, wait: bool = False) -> Iterator[Claim | None]:
        if self._code:
            raise _database_error(self._code, self._message)
        yield None


@pytest.mark.parametrize("code", [54, 60, 8177, 30006])
def test_a_client_that_another_engine_has_waits(code: int) -> None:
    assert Engine(_Failing(code), 200).decide_for("11111111") == 0


@pytest.mark.parametrize("code", [942, 1031, 3113, 20001])
def test_any_other_error_is_not_swallowed(code: int) -> None:
    with pytest.raises(oracledb.DatabaseError):
        Engine(_Failing(code), 200).decide_for("11111111")


def test_a_payee_that_somebody_else_has_just_paid_is_a_race() -> None:
    store = _Failing(1, "unique constraint (BANK.KNOWN_PAYEES_PK) violated on table X")
    assert Engine(store, 200).decide_for("11111111") == 0


@pytest.mark.parametrize("key", ["DECISIONS_PK", "DECISIONS_ONE_AT_A_TIME"])
def test_any_other_broken_key_is_no_race(key: str) -> None:
    """It will be in the way the next time too, and the time after that."""
    store = _Failing(1, f"unique constraint (BANK.{key}) violated")
    with pytest.raises(oracledb.DatabaseError):
        Engine(store, 200).decide_for("11111111")


class _Finished(Claim):
    def __init__(self, work: Work) -> None:
        self.work = work

    def finish(self, outcome: Outcome) -> None:
        pass


class _Several(EngineStore):
    """Clients that wait, of whom some cannot be decided."""

    def __init__(self, waiting: str, broken: str) -> None:
        self.waiting, self.broken = waiting, set(broken)
        self.asked: list[str] = []

    def clients_waiting(self, limit: int) -> list[str]:
        return [*self.waiting][:limit]

    @contextmanager
    def work(self, client_code: str, limit: int, *, wait: bool = False) -> Iterator[Claim | None]:
        self.asked.append(client_code)
        if client_code in self.broken:
            raise RuntimeError(f"a document of {client_code} changed")
        moment = datetime(2026, 12, 1, tzinfo=UTC)
        yield _Finished(Work(client_code, 0, 1, "digest", moment, [], {}))

    def rules(self, digest: str) -> RuleSet:
        return rule_set(rule("small", amount={"at_most": "100.00"}))

    def asked_now(self, engine: Engine) -> str:
        self.asked.clear()
        engine.run_once()
        return "".join(sorted(self.asked))


def test_a_client_that_fails_rests_and_the_others_go_on(monkeypatch: pytest.MonkeyPatch) -> None:
    now = 1_000.0
    monkeypatch.setattr("ruledesk.engine.loop.monotonic", lambda: now)
    store = _Several("abcde", broken="c")
    engine = Engine(store)
    assert store.asked_now(engine) == "abcde"
    assert store.asked_now(engine) == "abde", "c has one second"
    now += 1
    assert store.asked_now(engine) == "abcde"
    now += 1
    assert store.asked_now(engine) == "abde", "and then two"


def test_a_client_that_fails_makes_the_engine_unwell(monkeypatch: pytest.MonkeyPatch) -> None:
    now = 1_000.0
    monkeypatch.setattr("ruledesk.engine.loop.monotonic", lambda: now)
    store = _Several("abcde", broken="ce")
    engine = Engine(store)
    for _ in range(5):
        engine.run_once()
        now += 15
    store.broken.remove("e")
    now += 30
    engine.run_once()
    assert engine.problems() == ["clients that get no decisions: 1, the first for 105 s"]
    store.waiting = "abde"
    engine.run_once()
    assert engine.problems() == [], "somebody has put it right"


def test_rests_do_not_grow_forever(monkeypatch: pytest.MonkeyPatch) -> None:
    now = 1_000.0
    monkeypatch.setattr("ruledesk.engine.loop.monotonic", lambda: now)
    store = _Several("a", broken="a")
    engine = Engine(store)
    times = []
    while now < 1_200:
        if store.asked_now(engine):
            times.append(now - 1_000)
        now += 1
    assert times == [0, 1, 3, 7, 15, 31, 61, 91, 121, 151, 181]


class _Locked(EngineStore):
    """Clients that somebody has. Notes for whom the engine waited, and when."""

    def __init__(self, waiting: str, clock: Callable[[], float]) -> None:
        self.waiting, self._clock = waiting, clock
        self.waits: list[tuple[str, float]] = []

    def clients_waiting(self, limit: int) -> list[str]:
        return [*self.waiting]

    @contextmanager
    def work(self, client_code: str, limit: int, *, wait: bool = False) -> Iterator[Claim | None]:
        if wait:
            self.waits.append((client_code, self._clock()))
            raise _database_error(30006, "resource busy; acquire with WAIT timeout expired")
        yield None


def test_an_engine_waits_for_a_client_that_stays_locked(monkeypatch: pytest.MonkeyPatch) -> None:
    now = 0.0
    monkeypatch.setattr("ruledesk.engine.loop.monotonic", lambda: now)
    store = _Locked("a", lambda: now)
    engine = Engine(store)
    while now < 61:
        engine.run_once()
        now += 1
    assert [when for _, when in store.waits] == list(range(5, 61, 5))
    assert engine.problems() == ["clients that get no decisions: 1, the first for 61 s"]
    store.waiting = ""
    engine.run_once()
    assert engine.problems() == []


def test_an_engine_waits_for_one_client_and_not_for_all(monkeypatch: pytest.MonkeyPatch) -> None:
    now = 0.0
    monkeypatch.setattr("ruledesk.engine.loop.monotonic", lambda: now)
    store = _Locked("abcdefgh", lambda: now)
    engine = Engine(store)
    for now in (0.0, 5.0, 6.0):  # noqa: B007 - the clock of the engine
        engine.run_once()
    assert len(store.waits) == 1


def test_many_failures_in_a_row_are_not_about_the_clients() -> None:
    """Going on would only ask a database that is in trouble two hundred times more."""
    store = _Several("abcdefgh", broken="abcdefgh")
    engine = Engine(store)
    with pytest.raises(RuntimeError):
        engine.run_once()
    assert len(store.asked) == 3


@pytest.mark.parametrize("trouble", ["the database is gone", "the rules are locked"])
@pytest.mark.parametrize("fine", ["nobody waits", "another engine has the client"])
def test_an_engine_that_gets_nothing_done_is_unwell(
    trouble: str, fine: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two runs with trouble and three that are fine. Each takes 40 seconds."""
    now, stop = 1_000.0, threading.Event()
    problems: list[list[str]] = []
    monkeypatch.setattr("ruledesk.engine.loop.monotonic", lambda: now)

    class Store(_Failing):
        def clients_waiting(self, limit: int) -> list[str]:
            nonlocal now
            problems.append(engine.problems())
            now += 40
            if len(problems) == 5:
                stop.set()
            this_time = trouble if len(problems) < 3 else fine
            if this_time == "the database is gone":
                raise ConnectionError("no answer")
            self._code = 54 if this_time == "the rules are locked" else 0
            return [] if this_time == "nobody waits" else ["11111111"]

    engine = Engine(Store(0), idle_seconds=0)
    engine.run(stop)
    assert problems == [[], [], ["no success for 80 s"], [], []]


class _Counting(EngineStore):
    def __init__(self) -> None:
        self.read: list[str] = []

    def rules(self, digest: str) -> RuleSet:
        self.read.append(digest)
        return rule_set(rule("small", amount={"at_most": "1.00"}))


def test_the_engine_reads_rules_once_and_remembers_the_last_few() -> None:
    store = _Counting()
    engine = Engine(store, 200)
    for digest in "aabbccddee":
        engine._decider(digest)
    assert store.read == [*"abcde"]
    assert [*engine._deciders] == [*"bcde"]
