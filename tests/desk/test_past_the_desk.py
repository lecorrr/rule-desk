"""Rules that somebody switches in the bank's database, without the desk."""

from __future__ import annotations

import pytest
from harness import Harness, new_harness, rules
from samples import repository

from ruledesk.core.change import Stage

BEFORE, AFTER = rules(), rules("2 000.00")


@pytest.fixture
def harness() -> Harness:
    return new_harness()


def in_force(harness: Harness) -> tuple[str, str]:
    """The digests on test and in production."""
    test, production = harness.test.in_force(), harness.production.in_force()
    assert test is not None
    assert production is not None
    return test.digest, production.digest


def test_rules_that_somebody_put_in_force_past_the_desk_stay(harness: Harness) -> None:
    """The desk does not fight with people. It says that its release is no longer in force."""
    number = harness.propose(repository("2 000.00"))
    harness.advance(number, Stage.WATCH)
    others = rules("700.00")
    harness.production.roll_out(99, others, AFTER.digest, "вручну, серед ночі")
    harness.run()
    assert harness.stage(number) is Stage.ABORTED
    assert "вручну, серед ночі" in harness.change(number).waiting_for[0]
    assert in_force(harness)[1] == others.digest


def test_rules_that_somebody_put_on_test_end_the_trial(harness: Harness) -> None:
    number = harness.propose(repository("2 000.00"))
    harness.advance(number, Stage.TEST)
    now = harness.test.in_force()
    assert now is not None
    harness.test.roll_out(99, rules("3 000.00"), now.digest, "спробувати своє")
    harness.run()
    change = harness.change(number)
    assert change.stage is Stage.ABORTED
    assert change.waiting_for == ("на тесті діють уже інші правила: спробувати своє",)
    assert in_force(harness) == (rules("3 000.00").digest, BEFORE.digest)


def test_rules_that_came_past_the_desk_are_reported_until_they_are_gone(harness: Harness) -> None:
    """Also when no change is under way: the password of the desk is all that it takes."""

    def drift() -> str | None:
        harness.run()
        return harness.desk.deployer.drift

    assert drift() is None
    harness.production.roll_out(99, AFTER, BEFORE.digest, "хтось уночі")
    assert drift() == "production has rules that came past the desk: switch 2, «хтось уночі»"
    harness.production.roll_back(99, BEFORE, AFTER.digest, "INC-1")
    assert drift() is None


def test_rules_that_come_back_are_watched_again(harness: Harness) -> None:
    """Somebody displaces them in the middle of the watch, and thinks better of it."""
    number = harness.propose(repository("2 000.00"))
    harness.advance(number, Stage.WATCH)
    others = rules("700.00")
    harness.production.roll_out(99, others, AFTER.digest, "вручну")
    harness.run()
    assert harness.stage(number) is Stage.ABORTED
    harness.clock.forward(days=1)
    harness.production.roll_back(99, AFTER, others.digest, "не те")
    harness.run()
    change = harness.change(number)
    assert change.stage is Stage.WATCH
    assert harness.issue(number).status == "Під наглядом"
    assert change.release is not None
    assert change.release.production is not None
    assert change.release.production.since == harness.clock.at, "the hour begins anew"

    harness.clock.forward(minutes=1)
    harness.documents(harness.production, *[150_000] * 3)
    harness.run()
    assert harness.stage(number) is Stage.ROLLED_BACK
    assert in_force(harness)[1] == BEFORE.digest
