"""Others act while the desk is in the middle of something: people, and its own other loops.

The desk asks Bitbucket, Jira and two databases one after another, and the world does not stand
still between two answers. Whatever happens in between, the end must be the one that it would have
been if everybody had waited politely.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from functools import partial

import pytest
from harness import ADDRESSES, JIRA_STATUSES, LOOPS, Harness, new_harness, rules
from hypothesis import event, given
from hypothesis import strategies as st
from samples import repository, rules_file
from world import AUTHOR, REVIEWER

from ruledesk.core.change import Stage
from ruledesk.core.releasing import CannotAbortError
from ruledesk.desk.operating import abort


@dataclass(frozen=True)
class Moment:
    """A change on its way, something that somebody does, and where the change has to end up."""

    limit: str
    stage: Stage
    """How far the change has come when the next run of the desk begins."""
    act: Callable[[Harness, int], object]
    end: Stage


def _commit(harness: Harness, number: int) -> None:
    files = {"rules.yaml": rules_file("9 000.00")}
    branch = harness.bitbucket.pull_requests[number].branch.removeprefix("refs/heads/")
    harness.person(AUTHOR).commit(branch, files, "Ще трохи")


ORDINARY, HIGH = "2 000.00", "20 000.00"
MOMENTS = {
    "approves": Moment(ORDINARY, Stage.APPROVAL, Harness.approve, Stage.APPROVED),
    "approves the risk": Moment(HIGH, Stage.APPROVAL, Harness.approve_risk, Stage.APPROVED),
    "merges": Moment(ORDINARY, Stage.APPROVED, Harness.merge, Stage.TEST),
    "merges a risk": Moment(HIGH, Stage.APPROVED, Harness.merge, Stage.TEST),
    "commits": Moment(ORDINARY, Stage.APPROVED, _commit, Stage.APPROVAL),
    "commits to a risk": Moment(HIGH, Stage.APPROVED, _commit, Stage.APPROVAL),
    "thinks again": Moment(
        ORDINARY,
        Stage.APPROVED,
        lambda harness, number: harness.person(REVIEWER).approve(number, "UNAPPROVED"),
        Stage.APPROVAL,
    ),
    "declines": Moment(
        ORDINARY,
        Stage.APPROVED,
        lambda harness, number: harness.person(AUTHOR).decline(number),
        Stage.DECLINED,
    ),
    "deletes": Moment(
        ORDINARY,
        Stage.APPROVED,
        lambda harness, number: harness.person(AUTHOR).delete(number),
        Stage.DECLINED,
    ),
    "rolls back": Moment(
        ORDINARY,
        Stage.WATCH,
        lambda harness, _: harness.production.roll_back(
            1,
            harness.production.rules(harness.production.switches()[0].digest),
            harness.production.switches()[1].digest,
            "людина вирішила",
        ),
        Stage.ROLLED_BACK,
    ),
}


def on_its_way(moment: Moment) -> tuple[Harness, int]:
    harness = new_harness()
    number = harness.propose(repository(moment.limit))
    if moment.limit == HIGH:
        harness.run()
        harness.approve(number)
        if moment.stage is Stage.APPROVED:
            harness.run()
            harness.approve_risk(number)
    harness.advance(number, moment.stage)
    return harness, number


@pytest.mark.parametrize("name", MOMENTS)
def test_somebody_acts_between_two_calls(name: str) -> None:
    moment = MOMENTS[name]
    harness, _ = on_its_way(moment)
    before = len(harness.faults.calls)
    harness.run_once()
    calls = harness.faults.calls[before:]
    wrong = {}
    for call, what in enumerate(calls, start=1):
        harness, number = on_its_way(moment)
        harness.faults.at_call(call, partial(moment.act, harness, number))
        harness.run_once()
        harness.run()
        if harness.stage(number) is not moment.end:
            wrong[call, what] = (harness.stage(number), harness.change(number).waiting_for)
    assert wrong == {}


def when_the_window_opens() -> tuple[Harness, int]:
    """It is Thursday morning, and the desk has not yet seen that the rules may go out."""
    harness = new_harness()
    number = harness.propose(repository(ORDINARY))
    harness.advance(number, Stage.TEST)
    harness.clock.forward(hours=5)
    harness.documents(harness.test)
    harness.run()
    assert harness.stage(number) is Stage.SCHEDULED
    harness.clock.forward(hours=18)
    return harness, number


def _abort(harness: Harness, number: int) -> None:
    with suppress(CannotAbortError):
        abort(harness.registry, ADDRESSES, number, "передумали", lambda: harness.clock.at)


def test_a_person_aborts_a_change_between_two_calls() -> None:
    """Also when its rules are just going out. Then they are rolled back, because nobody would
    watch them."""
    harness, _ = when_the_window_opens()
    before = len(harness.faults.calls)
    harness.run_once()
    calls = harness.faults.calls[before:]
    assert "roll_out" in calls
    ends = {}
    for call in range(1, len(calls) + 1):
        harness, number = when_the_window_opens()
        harness.faults.at_call(call, partial(_abort, harness, number))
        harness.run_once()
        harness.run()
        stage, in_force = harness.stage(number), harness.production.in_force()
        assert in_force is not None
        ends[stage] = in_force.digest == rules().digest
        assert harness.issue(number).status == JIRA_STATUSES[stage]
    # Aborted in time, aborted too late, and refused because the rules were in production already.
    assert ends == {Stage.ABORTED: True, Stage.ROLLED_BACK: True, Stage.WATCH: False}


@given(moment=st.integers(1, 700), other=st.sampled_from(LOOPS))
def test_the_loops_of_the_desk_get_in_each_others_way(moment: int, other: str) -> None:
    """One loop is in the middle of a run when another one does a whole run of its own."""
    harness = new_harness()

    def cut_in() -> None:
        if harness.running_loop != other:  # no loop can get in its own way
            event(f"{other} cuts in on {harness.running_loop}")
            getattr(harness.desk, other).run_once()

    number = harness.propose(repository(HIGH))
    harness.faults.at_call(moment, cut_in)
    harness.run()
    harness.approve(number)
    harness.run()
    harness.approve_risk(number)
    harness.advance(number, Stage.DONE)
    assert harness.issue(number).status == "Завершено"
    comments = harness.person(AUTHOR).comments_on("RULE-1")
    assert len(comments) == len(set(comments))
