"""A pull request from its first check to the merge, with everybody's own part in it."""

from __future__ import annotations

from datetime import timedelta

import httpx
import pytest
from harness import Harness, new_harness, rules
from samples import iban, repository, rules_file
from world import AUTHOR, DESK, OFFICER, REVIEWER

from lab.fakes.jira import APPROVED, NEW, STATUSES, WAITING
from ruledesk.core.change import Approval, Role, Stage
from ruledesk.core.reading import read_rules

HIGH = "20 000.00"
"""The policy lets a second engineer alone allow payments up to 10 000.00."""


@pytest.fixture
def harness() -> Harness:
    return new_harness()


def test_a_check_ends_with_a_forecast_and_waits_for_a_second_engineer(harness: Harness) -> None:
    number = harness.propose(repository("2 000.00"))
    harness.run()
    change = harness.change(number)
    assert (change.issue, change.author) == ("RULE-1", AUTHOR)
    assert change.stage is Stage.APPROVAL
    assert change.waiting_for == ("погодження другого інженера в Bitbucket",)
    assert change.check is not None
    assert change.check.impact is not None
    forecast = change.check.impact.forecast
    # Three days with 500, 900, 1 500, 2 500 and 9 000 hryvnias each: one more of them passes.
    assert (forecast.documents.count, forecast.changed.count) == (15, 3)
    assert forecast.newly_posted.amount == 450_000
    assert harness.builds(number) == {"check": "SUCCESSFUL", "approval": "INPROGRESS"}
    assert harness.issue(number).status == WAITING


def test_a_merge_becomes_a_release_with_the_names_of_who_approved(harness: Harness) -> None:
    number = harness.propose(repository("2 000.00"))
    harness.advance(number, Stage.APPROVED)
    assert harness.builds(number) == {"check": "SUCCESSFUL", "approval": "SUCCESSFUL"}
    harness.merge(number)
    harness.run()
    change = harness.change(number)
    assert change.stage is Stage.TEST
    assert change.approvals == (Approval(login=REVIEWER.casefold(), role=Role.REVIEWER),)
    assert change.release is not None
    assert (change.release.digest, change.release.base) == (
        rules("2 000.00").digest,
        rules().digest,
    )


def test_mistakes_are_shown_and_can_be_corrected(harness: Harness) -> None:
    broken = {"rules.yaml": rules_file("2 000.00").replace("action: post", "action: past")}
    number = harness.propose(broken)
    harness.run()
    assert harness.stage(number) is Stage.CHECKING
    assert harness.builds(number)["check"] == "FAILED"
    head = harness.bitbucket.pull_requests[number].head
    (annotation,) = harness.bitbucket.annotations[head, "rule-desk"]
    assert (annotation["path"], annotation["line"]) == ("rules.yaml", 4)
    assert harness.issue(number).status == NEW

    harness.person(AUTHOR).commit("rule-1", {"rules.yaml": rules_file("2 000.00")}, "Виправлено")
    harness.run()
    assert harness.stage(number) is Stage.APPROVAL
    assert harness.builds(number)["check"] == "SUCCESSFUL"


@pytest.mark.parametrize(
    ("title", "why"),
    [
        ("Підняти ліміт", "назва пул-реквеста має починатися з номера задачі"),
        ("RULE-99 Підняти ліміт", "задачі RULE-99 немає в Jira"),
    ],
)
def test_a_change_belongs_to_an_issue(harness: Harness, title: str, why: str) -> None:
    number = harness.person(AUTHOR).propose(title, "somewhere", repository("2 000.00"))
    harness.run()
    change = harness.change(number)
    assert (change.stage, change.issue) == (Stage.CHECKING, None)
    assert change.check is not None
    assert why in str([str(problem) for problem in change.check.problems])

    issue = harness.person(AUTHOR).open_issue("Підняти ліміт")
    harness.person(AUTHOR).rename(number, f"{issue} Підняти ліміт")
    harness.run()
    assert harness.stage(number) is Stage.APPROVAL
    assert harness.issue(number).status == WAITING


# --- approvals


def test_nobody_approves_a_change_of_their_own(harness: Harness) -> None:
    """The author has a colleague who added a commit: neither of them is a second pair of eyes."""
    number = harness.propose(repository("2 000.00"))
    harness.person(REVIEWER).commit("rule-1", {"README.md": "Ліміти"}, "Дрібниця")
    harness.approve(number)
    harness.run()
    assert harness.stage(number) is Stage.APPROVAL
    assert harness.change(number).approvals == ()


def test_an_approval_is_for_what_was_seen(harness: Harness) -> None:
    number = harness.propose(repository("2 000.00"))
    harness.advance(number, Stage.APPROVED)
    harness.person(AUTHOR).commit("rule-1", {"rules.yaml": rules_file("9 000.00")}, "Ще трохи")
    harness.run()
    assert harness.stage(number) is Stage.APPROVAL
    assert harness.change(number).approvals == ()
    assert harness.builds(number)["approval"] == "INPROGRESS"


def test_a_high_impact_waits_for_the_risk_officer_as_well(harness: Harness) -> None:
    number = harness.propose(repository(HIGH))
    harness.run()
    change = harness.change(number)
    assert change.check is not None
    (why,) = change.check.why_high
    assert "одним платежем без людини зможе пройти" in why
    assert len(change.waiting_for) == 2
    assert harness.issue(number).status == WAITING

    harness.approve(number)
    harness.run()
    assert harness.change(number).waiting_for == ("погодження ризик-офіцера в Jira",)
    harness.approve_risk(number)
    harness.run()
    change = harness.change(number)
    assert change.stage is Stage.APPROVED
    assert [approval.login for approval in change.approvals] == [OFFICER, REVIEWER.casefold()]
    assert harness.issue(number).status == APPROVED


def test_the_risk_officer_answers_the_question_about_this_check(harness: Harness) -> None:
    """An approval that came before the last commit says nothing about it."""
    number = harness.propose(repository(HIGH))
    harness.run()
    harness.approve_risk(number)
    harness.run()
    assert harness.change(number).waiting_for == ("погодження другого інженера в Bitbucket",)
    harness.person(AUTHOR).commit("rule-1", {"rules.yaml": rules_file("90 000.00")}, "Ще трохи")
    harness.run()
    harness.approve(number)
    harness.run()
    assert harness.change(number).waiting_for == ("погодження ризик-офіцера в Jira",)
    assert harness.issue(number).status == WAITING, "the question has to be asked again"
    harness.approve_risk(number)
    harness.run()
    assert harness.stage(number) is Stage.APPROVED


def test_a_risk_officer_may_be_quicker_than_the_desk(harness: Harness) -> None:
    """They approve in the very moment in which the issue reaches them."""
    number = harness.propose(repository(HIGH))

    def approve_at_once(call: str) -> None:
        if "Jira POST" in call and "transitions" in call:
            harness.faults.meanwhile = None
            harness.approve_risk(number)

    harness.faults.meanwhile = approve_at_once
    harness.approve(number)
    harness.run()
    assert harness.stage(number) is Stage.APPROVED


def test_nobody_else_can_approve_a_risk(harness: Harness) -> None:
    """Jira would let them: the desk looks at who did it."""
    number = harness.propose(repository(HIGH))
    harness.run()
    issue = harness.change(number).issue
    assert issue is not None
    harness.approve(number)
    for login in (AUTHOR, DESK):
        harness.person(login).approve_issue(issue)
        harness.run()
        assert harness.change(number).waiting_for == ("погодження ризик-офіцера в Jira",)
        harness.person(login).move_issue(issue, WAITING)
    harness.approve_risk(number)
    harness.run()
    assert harness.stage(number) is Stage.APPROVED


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


def test_an_issue_has_one_pull_request_at_a_time(harness: Harness) -> None:
    """Otherwise the officer approves the change they were shown, and another one goes along."""
    first = harness.propose(repository(HIGH))
    harness.run()
    key = harness.issue(first).key
    second = harness.person("i.bondar").propose(
        f"{key} Ще трохи", "second", repository("90 000.00")
    )
    harness.run()
    harness.approve(second)
    harness.approve_risk(first)
    harness.run()
    waiting = harness.change(second)
    assert (waiting.stage, waiting.issue) == (Stage.CHECKING, None)
    assert waiting.check is not None
    assert waiting.check.problems[0].text == (
        f"задачу {key} вже веде пул-реквест {first}, для цього потрібна своя"
    )
    assert Approval(login="n.shevchuk", role=Role.RISK_OFFICER) in harness.change(first).approvals

    harness.person("i.bondar").decline(first)
    harness.run()
    after = harness.change(second)
    assert (after.stage, after.issue) == (Stage.APPROVAL, key), "the issue is free again"
    assert "погодження ризик-офіцера в Jira" in after.waiting_for, "for this one nobody was asked"


def test_a_merge_into_another_branch_is_no_release(harness: Harness) -> None:
    """Approved for the main branch, and redirected afterwards: the main branch never gets it."""
    number = harness.propose(repository("2 000.00"))
    harness.advance(number, Stage.APPROVED)
    author = harness.person("i.bondar")
    author.commit("side", {"rules.yaml": "# elsewhere\n"}, "side", start="main")
    author.redirect(number, "side")
    harness.run()
    assert harness.stage(number) is Stage.DECLINED
    assert harness.change(number).release is None
    author.redirect(number, "main")
    harness.run()
    assert harness.stage(number) is Stage.APPROVED, "and back again"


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


@pytest.mark.parametrize("answer_is_lost", [False, True])
def test_the_risk_officer_is_asked_again_after_a_reopening(
    harness: Harness, answer_is_lost: bool
) -> None:
    number = harness.propose(repository("20 000.00"))
    harness.run()
    harness.person(AUTHOR).decline(number)
    jira = harness.connections["Jira"]
    if answer_is_lost:  # the issue has moved, and the desk does not know
        jira.loses_answer = lambda: harness.issue(number).status == STATUSES[8]
        harness.try_to_run()
        jira.loses_answer = lambda: False
    else:
        harness.run()
    assert harness.issue(number).status == STATUSES[8]
    harness.person(AUTHOR).reopen(number)
    harness.clock.forward(minutes=11)
    harness.run()
    assert (harness.stage(number), harness.issue(number).status) == (Stage.APPROVAL, WAITING)
    harness.approve(number)
    harness.approve_risk(number)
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


def test_a_change_that_has_ended_does_not_begin_again(harness: Harness) -> None:
    number = harness.propose(repository("2 000.00"))
    harness.advance(number, Stage.DONE)
    before = harness.change(number)
    harness.bitbucket.pull_requests[number].state = "OPEN"  # whatever Bitbucket says
    harness.run()
    assert harness.change(number) == before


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


def test_texts_from_people_do_not_carry_account_numbers(harness: Harness) -> None:
    number = harness.propose(repository("2 000.00"))
    harness.advance(number, Stage.DONE)
    texts = [page.body for page in harness.confluence.pages.values()]
    texts += harness.person(AUTHOR).comments_in(number)
    texts += harness.person(AUTHOR).comments_on("RULE-1")
    assert "UA…" in str(texts)
    assert iban(1) not in str(texts)


def test_a_pull_request_without_an_answer_does_not_block_the_next(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Bitbucket fails over the commits of one, and the other is as well as ever."""
    first = harness.propose(repository("2 000.00"))
    second = harness.propose(repository("500.00"), title="Знизити ліміт")
    connection = harness.connections["Bitbucket"]
    answer = connection.handle_request

    def handle_request(request: httpx.Request) -> httpx.Response:
        if f"/pull-requests/{first}/commits" in request.url.path:
            return httpx.Response(500)
        return answer(request)

    monkeypatch.setattr(connection, "handle_request", handle_request)
    harness.run()
    assert harness.registry.change(first) is None
    assert harness.stage(second) is Stage.APPROVAL


@pytest.mark.parametrize(("days", "history"), [(3, None), (6, 3)])
def test_a_young_bank_is_judged_by_the_days_it_has(
    harness: Harness, days: int, history: int | None
) -> None:
    """It has decided documents for three days."""
    policy = repository()["policy.yaml"].replace("{days: 3,", f"{{days: {days},")
    limit = "newly_posted_per_day: 100 000.00"
    assert limit in policy
    harness.commit_to_main({"policy.yaml": policy.replace(limit, "newly_posted_per_day: 1 200.00")})
    files = dict(harness.bitbucket.files_at("main")) | {
        "rules.yaml": repository("2 000.00")["rules.yaml"]
    }
    number = harness.propose(files)
    harness.run()
    check = harness.change(number).check
    assert check is not None
    assert check.impact is not None
    assert check.impact.days == history
    assert check.days == 3
    # Three times 1 500 hryvnias in three days
    (reason,) = check.why_high
    assert "1 500.00 грн на день" in reason.replace("\u00a0", " ")
    assert "за 3 дн." in str(harness.confluence.pages)


def test_the_daily_limit_of_a_client_needs_the_risk_officer(harness: Harness) -> None:
    """Nobody came near the limit, so the forecast sees no difference."""
    policy = repository()["policy.yaml"].replace(
        "high_impact:\n", "high_impact:\n  client_day_without_person: 50 000.00\n"
    )
    now = repository()["rules.yaml"]
    limit = "amount: {at_most: 1 000.00}"
    assert limit in now
    limited = now.replace(limit, f"{limit}\n      today: {{total_at_most: 40 000.00}}")
    with_limit = read_rules({"rules.yaml": limited})
    harness.production.roll_out(1_000, with_limit, rules().digest, "з лімітом")
    harness.commit_to_main({"policy.yaml": policy, "rules.yaml": limited})
    number = harness.propose(dict(harness.bitbucket.files_at("main")) | {"rules.yaml": now})
    harness.run()
    check = harness.change(number).check
    assert check is not None
    assert check.impact is not None
    assert check.impact.forecast.changed.count == 0
    (reason,) = check.why_high
    assert "провести без людини скільки завгодно на день" in reason
    assert "погодження ризик-офіцера в Jira" in harness.change(number).waiting_for


def test_an_old_forecast_is_made_again_and_approved_again(harness: Harness) -> None:
    number = harness.propose(repository(HIGH))
    harness.run()
    harness.approve(number)
    harness.approve_risk(number)
    harness.run()
    first = harness.change(number).check
    assert first is not None
    assert harness.stage(number) is Stage.APPROVED

    harness.clock.forward(days=7)
    harness.run()
    second = harness.change(number)
    assert second.check is not None
    assert second.check.subject == first.subject
    assert second.check.checked_at >= first.checked_at + timedelta(days=7)
    assert second.waiting_for == ("погодження ризик-офіцера в Jira",)
    assert harness.issue(number).status == WAITING
    harness.approve_risk(number)
    harness.run()
    assert harness.stage(number) is Stage.APPROVED
