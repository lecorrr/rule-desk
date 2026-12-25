"""A pull request from its first check to the merge, with everybody's own part in it."""

from __future__ import annotations

import pytest
from harness import Harness, new_harness
from samples import repository, rules_file
from world import AUTHOR, REVIEWER

from ruledesk.core.change import Stage


@pytest.fixture
def harness() -> Harness:
    return new_harness()


# --- approvals


def test_nobody_approves_a_change_of_their_own(harness: Harness) -> None:
    """The author has a colleague who added a commit: neither of them is a second pair of eyes."""
    number = harness.propose(repository("2 000.00"))
    harness.person(REVIEWER).commit("rule-1", {"README.md": "Ліміти"}, "Дрібниця")
    harness.approve(number)
    harness.run()
    assert harness.stage(number) is Stage.APPROVAL
    assert harness.change(number).approvals == ()


def test_a_pull_request_cannot_loosen_its_own_policy(harness: Harness) -> None:
    files = repository("2 000.00")
    files["policy.yaml"] = files["policy.yaml"].replace("[o.koval, i.bondar]", f"[{AUTHOR}]")
    number = harness.propose(files)
    harness.approve(number)
    harness.run()
    change = harness.change(number)
    assert change.check is not None
    assert change.check.policy is not None
    assert "o.koval" in change.check.policy.reviewers
    assert "policy.yaml" in change.check.why_high[0]
    assert change.waiting_for == ("погодження ризик-офіцера в Jira",)


# --- the main branch moves on


def test_a_branch_has_to_have_the_main_one_in_it(harness: Harness) -> None:
    """Otherwise the forecast would be about rules that nobody is going to merge."""
    first = harness.propose(repository("2 000.00"))
    second = harness.propose({"README.md": "Правила"})
    harness.advance(first, Stage.APPROVED)
    harness.merge(first)
    harness.run()
    change = harness.change(second)
    assert change.stage is Stage.CHECKING
    assert change.check is not None
    assert "гілка відстала" in change.check.problems[0].text


def test_a_change_of_text_ends_with_its_merge(harness: Harness) -> None:
    number = harness.propose({"README.md": "Правила і їхні межі"})
    harness.advance(number, Stage.APPROVED)
    harness.merge(number)
    harness.run()
    change = harness.change(number)
    assert (change.stage, change.release) == (Stage.DONE, None)
    assert harness.test.in_force() == harness.test.switches()[0]


# --- other ends


def test_a_merge_past_the_desk_does_not_reach_the_bank(harness: Harness) -> None:
    """An administrator can merge whatever the builds say."""
    number = harness.propose(repository("2 000.00"))
    harness.run()
    harness.bitbucket.required_builds.clear()
    harness.merge(number)
    harness.run()
    assert harness.stage(number) is Stage.ABORTED
    assert "в обхід" in harness.change(number).waiting_for[0]
    assert len(harness.test.switches()) == len(harness.production.switches()) == 1


def test_a_merge_that_gives_other_rules_than_approved_ends_there(harness: Harness) -> None:
    """The main branch moved right before the merge, and the desk has not seen it yet."""
    number = harness.propose({"README.md": "Правила і їхні межі"})
    harness.advance(number, Stage.APPROVED)
    harness.commit_to_main({"rules.yaml": rules_file("90 000.00")})
    harness.merge(number)
    harness.run()
    change = harness.change(number)
    assert (change.stage, change.release) == (Stage.ABORTED, None)
    assert "не ті, що погоджені" in change.waiting_for[0]


def test_a_merge_between_two_runs_is_a_merge_past_the_desk(harness: Harness) -> None:
    """The desk never saw this pull request while it was open."""
    number = harness.propose(repository("2 000.00"))
    harness.bitbucket.required_builds.clear()
    harness.desk.reviewer.run_once()
    harness.merge(number)
    harness.run()
    assert harness.stage(number) is Stage.ABORTED


def test_a_declined_pull_request_can_be_reopened(harness: Harness) -> None:
    number = harness.propose(repository("2 000.00"))
    harness.run()
    harness.person(AUTHOR).decline(number)
    harness.run()
    assert harness.stage(number) is Stage.DECLINED
    harness.person(AUTHOR).reopen(number)
    harness.approve(number)
    harness.run()
    assert harness.stage(number) is Stage.APPROVED


def test_a_deleted_pull_request_is_an_end_too(harness: Harness) -> None:
    number = harness.propose(repository("2 000.00"))
    harness.run()
    harness.person(AUTHOR).delete(number)
    harness.run()
    change = harness.change(number)
    assert (change.stage, change.waiting_for) == (Stage.DECLINED, ("пул-реквест видалено",))


def test_one_that_was_deleted_before_the_desk_saw_it_leaves_no_trace(harness: Harness) -> None:
    number = harness.propose(repository("2 000.00"))
    harness.faults.at_call(2, lambda: harness.person(AUTHOR).delete(number))  # right after the list
    harness.run()
    assert harness.registry.change(number) is None
    assert harness.faults.calls[1].endswith("/pull-requests")


# --- the forecast


def test_no_forecast_when_the_past_cannot_be_explained(harness: Harness) -> None:
    """The engine decided something that the rules of the day do not say. Nobody knows why yet, so
    nothing can be said about next month either."""
    harness.falsify(harness.production)
    number = harness.propose(repository("2 000.00"))
    harness.run()
    change = harness.change(number)
    assert change.stage is Stage.CHECKING
    assert change.check is not None
    (problem,) = change.check.problems
    assert "повтор розійшовся з рішеннями рушія: 1 документ" in problem.text
