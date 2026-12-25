"""The loop of the engine, without a database."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from types import SimpleNamespace

import oracledb
import pytest
from samples import rule, rule_set

from ruledesk.core.model import RuleSet
from ruledesk.engine.loop import Engine
from ruledesk.engine.store import Claim, EngineStore


class _Failing(EngineStore):
    def __init__(self, code: int) -> None:
        self._code = code

    @contextmanager
    def work(self, client_code: str, limit: int) -> Iterator[Claim | None]:
        if self._code:
            raise oracledb.DatabaseError(SimpleNamespace(code=self._code, message="no"))
        yield None


@pytest.mark.parametrize("code", [1, 54, 60, 8177, 30006])
def test_a_client_that_another_engine_has_waits(code: int) -> None:
    assert Engine(_Failing(code), 200).decide_for("11111111") == 0


@pytest.mark.parametrize("code", [942, 1031, 3113, 20001])
def test_any_other_error_is_not_swallowed(code: int) -> None:
    with pytest.raises(oracledb.DatabaseError):
        Engine(_Failing(code), 200).decide_for("11111111")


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
