"""What the desk relies on in an environment: one in memory, and one on Oracle with an engine."""

from __future__ import annotations

import multiprocessing
import random
from collections.abc import Callable, Sequence
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass
from datetime import datetime, timedelta

import pytest
from bank import Bank
from changes import LONG_RULES, NEW, OLD
from in_memory import Clock, InMemoryBank
from samples import document, iban, rule, rule_set, tax_ids

from ruledesk.adapters.replaying import ReplayingEnvironment
from ruledesk.core.change import Rollout
from ruledesk.core.model import KYIV, Document, RuleSet
from ruledesk.core.replay import Comparison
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


def in_memory(now: datetime) -> Place:
    bank = InMemoryBank(Clock(now))
    return Place(
        environment=bank,
        start=lambda rules: bank.start(rules, "for a test"),
        send=lambda documents: bank.send(*documents),
        decide=bank.decide_all,
    )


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


@pytest.fixture(params=["memory", "oracle"])
def place(request: pytest.FixtureRequest) -> Place:
    if request.param == "memory":
        return in_memory(datetime.now(KYIV))
    return on_oracle(request.getfixturevalue("bank"), request.getfixturevalue("replaying"))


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


def test_the_history_begins_with_the_oldest_document_that_was_decided(place: Place) -> None:
    environment = place.environment
    place.start(OLD)
    days = [place.ago(days=days) for days in (3, 9, 5)]
    assert environment.first_day() is None
    place.send([document(submitted_at=moment) for moment in days])
    assert environment.first_day() is None, "nothing is decided"
    place.decide()
    assert environment.first_day() == days[1].astimezone(KYIV).date()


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


_RULES = rule_set(
    rule("staff", client={"in_list": "clients"}, today={"total_at_most": "9 000.00"}),
    rule("again", "review", repeated={"within_hours": 24}),
    rule("new", payee={"newer_than_days": 30}, today={"count_at_most": 4}, channel=["web"]),
    rule("rent", purpose={"contains_any": ["оренд"]}, amount={"at_most": "5 000.00"}),
    rule("night", "reject", time={"outside": "07:00-22:00"}),
    rule("small", amount={"at_most": "1 000.00"}),
    lists={"clients": tax_ids("20000001", "20000002")},
)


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


def _documents(dice: random.Random, now: datetime) -> list[Document]:
    return [
        document(
            client_code=f"{20_000_000 + dice.randrange(8)}",
            payee_iban=iban(dice.randrange(5)),
            amount=dice.choice([30_000, 90_000, 100_000, 100_001, 450_000, 700_000]),
            purpose=dice.choice(["Оплата оренди", "За послуги", "Аванс", "орєнда"]),
            channel=dice.choice(["web", "file", "api"]),
            submitted_at=now - timedelta(minutes=dice.randrange(3 * 24 * 60)),
        )
        for _ in range(400)
    ]


def _without_ids(found: Comparison) -> Comparison:
    """Oracle numbers documents its own way."""
    examples = sorted((replace_id(one) for one in found.examples), key=repr)
    return found.model_copy(update={"examples": tuple(examples)})


def replace_id(example: object) -> object:
    return example.model_copy(update={"document_id": 0})  # type: ignore[attr-defined]


@pytest.mark.parametrize("seed", range(3))
def test_the_bank_in_memory_is_the_bank(
    bank: Bank, replaying: ReplayingEnvironment, seed: int
) -> None:
    """The same documents give the same decisions and the same replays."""
    oracle = on_oracle(bank, replaying)
    now = oracle.environment.now()
    memory = in_memory(now)
    dice = random.Random(seed)  # noqa: S311 - not a secret
    documents = sorted(_documents(dice, now), key=lambda one: one.submitted_at)
    results = []
    for place in (oracle, memory):
        place.start(OLD)
        place.send(documents[:150])
        place.decide()
        place.environment.roll_out(1, _RULES, OLD.digest, "for a test")
        place.send(documents[150:])
        place.decide()
        days = ((now - timedelta(days=4)).date(), now.astimezone(KYIV).date())
        everything = place.environment.replay(Replay(*days, before=OLD, after=_RULES))
        since = place.environment.replay(Replay(*days, before=OLD, only_switch=2))
        results.append((_without_ids(everything), _without_ids(since), place.environment.span(2)))
    assert results[0] == results[1]
    assert results[0][0].unproven == 0
    assert results[0][0].documents.count == 400
    assert results[0][1].documents.count == 250
    assert len(results[0][0].shifts) > 5, "the rules hardly met the documents"
