"""What the desk relies on in an environment: one in memory, and one on Oracle with an engine."""

from __future__ import annotations

import multiprocessing
from collections.abc import Callable, Sequence
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass
from datetime import datetime, timedelta

import pytest
from bank import Bank
from changes import LONG_RULES, NEW, OLD
from samples import document, rule, rule_set

from ruledesk.adapters.replaying import ReplayingEnvironment
from ruledesk.core.change import Rollout
from ruledesk.core.model import KYIV, Document, RuleSet
from ruledesk.ports import Environment, Replay, Span, SwitchRejectedError


@dataclass(frozen=True, slots=True)
class Place:
    """An environment, and what happens in it without the desk."""

    environment: Environment
    start: Callable[[RuleSet], Rollout]
    send: Callable[[Sequence[Document]], list[int]]
    decide: Callable[[], object]

    def ago(self, **span: float) -> datetime:
        return self.environment.now() - timedelta(**span)


def on_oracle(bank: Bank, replaying: ReplayingEnvironment) -> Place:
    engine = bank.engine()

    def decide() -> None:
        while engine.run_once():
            pass

    return Place(
        environment=replaying,
        start=lambda rules: replaying.start(rules, "for a test"),
        send=bank.send,
        decide=decide,
    )


@pytest.fixture
def place(bank: Bank, replaying: ReplayingEnvironment) -> Place:
    return on_oracle(bank, replaying)


# --- rules


def test_an_environment_starts_with_its_first_rules(place: Place) -> None:
    environment = place.environment
    assert environment.in_force() is None
    rollout = place.start(OLD)
    found = environment.in_force()
    assert found is not None
    assert (found.switch, found.digest, found.reason) == (1, OLD.digest, "for a test")
    assert (found.release, found.rolled_back) == (None, None)
    assert (rollout.switch, rollout.previous, rollout.since) == (1, OLD.digest, found.since)
    assert found.since <= environment.now()
    assert environment.rules(OLD.digest) == OLD
    with pytest.raises(LookupError):
        environment.rules(NEW.digest)
    with pytest.raises(SwitchRejectedError):
        place.start(NEW)


def test_a_release_goes_out_once(place: Place) -> None:
    place.start(OLD)
    environment = place.environment
    first = environment.roll_out(12, NEW, OLD.digest, "RULE-7")
    assert (first.switch, first.previous) == (2, OLD.digest)
    assert environment.roll_out(12, NEW, OLD.digest, "RULE-7") == first
    found = environment.in_force()
    assert found is not None
    assert (found.switch, found.digest, found.release) == (2, NEW.digest, 12)
    assert (found.rolled_back, found.reason, found.since) == (None, "RULE-7", first.since)


def test_long_rules_go_out_like_short_ones(place: Place) -> None:
    place.start(OLD)
    rollout = place.environment.roll_out(1, LONG_RULES, OLD.digest, "довгий список")
    assert place.environment.rules(LONG_RULES.digest) == LONG_RULES
    now = place.ago()
    place.send([document(id=1, payee_tax_id="00000042", submitted_at=now)])
    place.decide()
    found = place.environment.replay(
        Replay(now.date(), now.date(), before=OLD, only_switch=rollout.switch)
    )
    assert found.unproven == 0


def test_a_switch_is_refused_when_other_rules_are_in_force(place: Place) -> None:
    place.start(OLD)
    environment = place.environment
    before = environment.in_force()
    with pytest.raises(SwitchRejectedError):
        environment.roll_out(12, OLD, NEW.digest, "RULE-7")
    assert environment.in_force() == before
    environment.roll_out(12, NEW, OLD.digest, "RULE-7")
    with pytest.raises(SwitchRejectedError):
        environment.roll_out(12, OLD, OLD.digest, "RULE-7")


def test_a_release_is_rolled_back_once(place: Place) -> None:
    place.start(OLD)
    environment = place.environment
    environment.roll_out(12, NEW, OLD.digest, "RULE-7")
    with pytest.raises(SwitchRejectedError):
        environment.roll_back(12, LONG_RULES, NEW.digest, "не те, що було до релізу")
    with pytest.raises(SwitchRejectedError):
        environment.roll_back(13, OLD, NEW.digest, "такого релізу не було")
    back = environment.roll_back(12, OLD, NEW.digest, "несподіванка")
    assert (back.switch, back.previous) == (3, NEW.digest)
    assert environment.roll_back(12, OLD, NEW.digest, "несподіванка") == back
    found = environment.in_force()
    assert found is not None
    assert (found.digest, found.release, found.rolled_back) == (OLD.digest, None, 12)


# --- documents


def test_what_was_decided_under_a_switch(place: Place) -> None:
    place.start(OLD)
    environment = place.environment
    assert environment.span(1) == Span(0, None, None)
    assert environment.oldest_waiting() is None
    oldest, later = place.ago(days=2), place.ago(minutes=5)
    place.send([document(submitted_at=later), document(submitted_at=oldest)])
    assert environment.oldest_waiting() == oldest
    place.decide()
    assert environment.oldest_waiting() is None
    assert environment.span(1) == Span(2, oldest.astimezone(KYIV).date(), oldest)
    environment.roll_out(12, NEW, OLD.digest, "RULE-7")
    assert environment.span(2) == Span(0, None, None)


def test_a_replay_can_look_at_one_switch(place: Place) -> None:
    """The documents before the switch still fill the totals of the day."""
    limit = rule_set(rule("daily", today={"total_at_most": "1 000.00"}))
    place.start(limit)
    environment, at = place.environment, place.ago(minutes=5)
    today = at.astimezone(KYIV).date()
    place.send([document(submitted_at=at, amount=80_000)])
    place.decide()
    environment.roll_out(12, NEW, limit.digest, "RULE-7")
    place.send([document(submitted_at=at, amount=30_000), document(submitted_at=at, amount=20_000)])
    place.decide()
    seen = environment.replay(Replay(today, today, before=limit, only_switch=2))
    assert (seen.documents.count, seen.unproven) == (2, 0)
    assert (seen.posted_before.amount, seen.posted_after.amount) == (20_000, 50_000)
    assert seen.loosened == {hour: tally for hour, tally in seen.loosened.items() if tally.count}
    assert seen.newly_posted.amount == 30_000


# --- both at once


def test_a_killed_replay_costs_one_replay(bank: Bank, replaying: ReplayingEnvironment) -> None:
    place = on_oracle(bank, replaying)
    place.start(OLD)
    place.send([document(id=1, submitted_at=place.ago(minutes=5))])
    place.decide()
    today = replaying.now().astimezone(KYIV).date()
    both_days = Replay(today - timedelta(days=1), today, before=OLD, after=NEW)
    expected = replaying.replay(both_days)
    for process in multiprocessing.active_children():
        process.kill()
    with pytest.raises(BrokenProcessPool):
        replaying.replay(both_days)
    assert replaying.replay(both_days) == expected
