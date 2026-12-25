"""What people do by hand, past the running desk."""

from __future__ import annotations

import pytest
from harness import ADDRESSES, Harness, new_harness, rules
from in_memory import Clock, InMemoryBank
from samples import repository, rules_file
from world import fake_world

from ruledesk.core.change import Stage
from ruledesk.core.reading import UnreadableError
from ruledesk.core.releasing import CannotAbortError
from ruledesk.desk.operating import (
    CommandError,
    abort,
    bootstrap,
    release_to_roll_back,
    require_rules,
    roll_back,
)


@pytest.fixture
def harness() -> Harness:
    return new_harness()


def abort_it(harness: Harness, number: int) -> None:
    abort(harness.registry, ADDRESSES, number, "RULE-9: передумали", lambda: harness.clock.at)


def test_a_person_can_abort_a_merged_change(harness: Harness) -> None:
    number = harness.propose(repository("2 000.00"))
    harness.advance(number, Stage.TEST)
    abort_it(harness, number)
    harness.documents(harness.test)
    harness.run()
    change = harness.change(number)
    assert change.stage is Stage.ABORTED
    assert change.waiting_for == ("зупинено вручну: RULE-9: передумали",)
    assert harness.issue(number).status == "Зупинено"
    assert "RULE-9: передумали" in harness.person("i.bondar").comments_on("RULE-1")[-1].replace(
        "&#58;", ":"
    ).replace("&#45;", "-")
    assert len(harness.production.switches()) == 1


@pytest.mark.parametrize(
    ("stage", "hint"),
    [
        (Stage.APPROVED, "відхиліть пул-реквест у Bitbucket"),
        (Stage.WATCH, "rollback"),
        (Stage.DONE, "уже закінчилося"),
    ],
)
def test_other_stages_cannot_be_aborted(harness: Harness, stage: Stage, hint: str) -> None:
    number = harness.propose(repository("2 000.00"))
    harness.advance(number, stage)
    before = harness.change(number)
    with pytest.raises(CannotAbortError, match=hint):
        abort_it(harness, number)
    assert harness.change(number) == before


def test_there_is_no_such_change(harness: Harness) -> None:
    with pytest.raises(CommandError, match="№7"):
        abort_it(harness, 7)


def test_a_rollback_by_hand_needs_nothing_but_the_database(harness: Harness) -> None:
    """The desk finds out later and tells everybody."""
    number = harness.propose(repository("2 000.00"))
    harness.advance(number, Stage.WATCH)
    now = release_to_roll_back(harness.production)
    assert (now.release, now.previous) == (1, rules().digest)
    roll_back(harness.production, now, "вручну: INC-5")
    in_force = harness.production.in_force()
    assert in_force is not None
    assert in_force.digest == rules().digest
    harness.run()
    change = harness.change(number)
    assert (change.stage, change.waiting_for) == (Stage.ROLLED_BACK, ("вручну: INC-5",))
    assert harness.incident(number) is not None


def test_a_release_is_rolled_back_once(harness: Harness) -> None:
    number = harness.propose(repository("2 000.00"))
    harness.advance(number, Stage.DONE)
    roll_back(harness.production, release_to_roll_back(harness.production), "вручну: INC-5")
    with pytest.raises(CommandError, match="реліз 1 уже повернуто: вручну: INC-5"):
        release_to_roll_back(harness.production)


def test_the_first_rules_cannot_be_rolled_back(harness: Harness) -> None:
    with pytest.raises(CommandError, match="перші правила"):
        release_to_roll_back(harness.production)
    with pytest.raises(CommandError, match="ще немає"):
        release_to_roll_back(InMemoryBank(Clock()))


# --- the first rules


def test_the_first_rules_come_from_the_main_branch() -> None:
    clock, code = Clock(), fake_world(repository()).bitbucket
    test, production = InMemoryBank(clock), InMemoryBank(clock)
    with pytest.raises(CommandError, match="на тесті ще немає правил"):
        require_rules(test, production)
    bootstrap(code, test, production)
    require_rules(test, production)
    for bank in (test, production):
        ((switch),) = bank.switches()
        assert (switch.digest, switch.reason) == (rules().digest, "перші правила")


def test_rules_that_are_there_stay() -> None:
    """Only a pull request changes them. A new test environment gets those of production."""
    clock, code = Clock(), fake_world(repository()).bitbucket
    test, production = InMemoryBank(clock), InMemoryBank(clock)
    production.start(rules("5 000.00"), "ще зі старої системи")
    for _ in range(2):
        bootstrap(code, test, production)
    ((on_test),), ((kept),) = test.switches(), production.switches()
    assert kept.reason == "ще зі старої системи"
    assert on_test.digest == kept.digest


def test_a_bootstrap_that_broke_off_goes_on() -> None:
    clock, code = Clock(), fake_world(repository()).bitbucket
    test, production = InMemoryBank(clock), InMemoryBank(clock)
    test.start(rules(), "перші правила")
    bootstrap(code, test, production)
    assert [len(bank.switches()) for bank in (test, production)] == [1, 1]
    assert production.switches()[0].digest == rules().digest


def test_rules_with_mistakes_do_not_become_the_first_ones() -> None:
    code = fake_world(repository() | {"rules.yaml": rules_file("багато")}).bitbucket
    test = InMemoryBank(Clock())
    with pytest.raises(UnreadableError, match=r"rules\.yaml:"):
        bootstrap(code, test, test)
    assert test.switches() == []
