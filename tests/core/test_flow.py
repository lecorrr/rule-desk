"""The next step of a change until its merge has become a release."""

from dataclasses import replace
from datetime import timedelta

import pytest
from flows import CHECK, SUBJECT, change
from pydantic import ValidationError
from samples import FILES, NOON, POLICY

from ruledesk.core.change import (
    Approval,
    ApprovalRequest,
    Change,
    Check,
    Role,
    Stage,
    Subject,
)
from ruledesk.core.flow import (
    Issue,
    IssueApproval,
    MakeRelease,
    MoveTo,
    Production,
    PullRequest,
    RunCheck,
    Step,
    holder_of,
    issue_key,
    merged_rules,
    review,
)
from ruledesk.core.reading import Problem, read_rules

HIGH = CHECK.model_copy(update={"why_high": ("велика сума",)})
OPEN = PullRequest(
    id=7,
    title="RULE-7 Підняти ліміт",
    author="i.bondar",
    authors=frozenset({"i.bondar", "guest"}),
    head="head",
    main="main",
    goes_to_main=True,
    is_open=True,
    merge_commit=None,
    approved_by=frozenset(),
)
IN_PRODUCTION = Production(base="old", now=NOON)
REVIEWED = replace(OPEN, approved_by=frozenset({"o.koval"}))
MERGED = replace(REVIEWED, is_open=False, merge_commit="merge")
ISSUE = Issue("RULE-7", is_emergency=False, approval=None)
REQUEST = ApprovalRequest(subject=SUBJECT, entry=40)
OLD_REQUEST = ApprovalRequest(subject=SUBJECT.updated(commit="older"), entry=40)
KOVAL = Approval(login="o.koval", role=Role.REVIEWER)
OFFICER = Approval(login="n.shevchuk", role=Role.RISK_OFFICER)
ENGINEER_MISSING = "погодження другого інженера в Bitbucket"
OFFICER_MISSING = "погодження ризик-офіцера в Jira"


def approved_in_jira(login: str = "n.shevchuk", entry: int = 41) -> Issue:
    return replace(ISSUE, approval=IssueApproval(login, entry))


def step(
    pull_request: PullRequest = OPEN,
    check: Check | None = CHECK,
    issue: Issue | None = ISSUE,
    request: ApprovalRequest | None = REQUEST,
    stage: Stage = Stage.CHECKING,
) -> Step:
    return review(change(stage, check=check), pull_request, issue, IN_PRODUCTION, request)


# --- before the merge


@pytest.mark.parametrize(
    ("title", "key"),
    [
        ("RULE-12 Підняти ліміт", "RULE-12"),
        ("[RULE-12] Підняти ліміт", "RULE-12"),
        ("Підняти ліміт RULE-12", None),
        ("rule-12 Підняти ліміт", None),
        ("RULE-0 Підняти ліміт", None),
        ("RULE-123a", None),
    ],
)
def test_the_title_says_which_issue_it_is(title: str, key: str | None) -> None:
    assert issue_key(title) == key


@pytest.mark.parametrize(
    ("pull_request", "issue", "base"),
    [
        (replace(OPEN, head="newer"), ISSUE, "old"),
        (replace(OPEN, main="newer"), ISSUE, "old"),
        (OPEN, replace(ISSUE, is_emergency=True), "old"),
        (OPEN, replace(ISSUE, key="RULE-8"), "old"),
        (OPEN, None, "old"),
        (OPEN, ISSUE, "another"),
    ],
)
def test_a_check_is_repeated_when_its_subject_changes(
    pull_request: PullRequest, issue: Issue | None, base: str
) -> None:
    found = review(change(), pull_request, issue, Production(base, NOON), REQUEST)
    assert found == RunCheck(
        Subject(
            issue=issue.key if issue else None,
            commit=pull_request.head,
            main=pull_request.main,
            base=base,
            is_emergency=issue is not None and issue.is_emergency,
        )
    )


def numbered(number: int, stage: Stage, issue: str | None = "RULE-7") -> Change:
    return change(stage).updated(pull_request=number, issue=issue)


@pytest.mark.parametrize(
    ("own", "others", "holder"),
    [
        (numbered(2, Stage.CHECKING, None), [], None),
        (numbered(2, Stage.CHECKING, None), [numbered(2, Stage.CHECKING, None)], None),
        (numbered(2, Stage.CHECKING, None), [numbered(1, Stage.WATCH, "RULE-70")], None),
        (numbered(2, Stage.CHECKING, None), [numbered(1, Stage.APPROVAL)], 1),
        (numbered(2, Stage.CHECKING, None), [numbered(3, Stage.APPROVAL)], 3),
        (numbered(2, Stage.CHECKING, None), [numbered(4, Stage.TEST), numbered(3, Stage.TEST)], 3),
        # both have it, which was possible once: one of the two gives way
        (numbered(2, Stage.APPROVAL), [numbered(2, Stage.APPROVAL)], None),
        (numbered(2, Stage.APPROVAL), [numbered(3, Stage.APPROVED)], None),
        (numbered(3, Stage.APPROVED), [numbered(2, Stage.APPROVAL)], 2),
        (numbered(2, Stage.APPROVAL), [numbered(3, Stage.TEST)], 3),
    ],
)
def test_an_issue_belongs_to_one_pull_request(
    own: Change, others: list[Change], holder: int | None
) -> None:
    assert holder_of("RULE-7", others, own) == holder


def test_a_new_pull_request_is_checked_first() -> None:
    assert step(check=None) == RunCheck(SUBJECT)


def test_mistakes_have_to_be_corrected() -> None:
    failed = CHECK.model_copy(update={"problems": (Problem("rules.yaml", 3, "не так"),)})
    approved = replace(OPEN, approved_by=frozenset({"o.koval"}))
    assert step(approved, failed) == MoveTo(
        Stage.CHECKING, ("виправлень, бо перевірка знайшла помилки",)
    )


@pytest.mark.parametrize(
    "approved_by",
    [
        set(),
        {"i.bondar"},  # the author
        {"somebody"},  # not a reviewer by the policy
        {"n.shevchuk"},  # an officer is not a reviewer
    ],
)
def test_an_ordinary_change_needs_a_second_engineer(approved_by: set[str]) -> None:
    found = step(replace(OPEN, approved_by=frozenset(approved_by)))
    assert found == MoveTo(Stage.APPROVAL, (ENGINEER_MISSING,))


def test_an_ordinary_change_does_not_need_an_officer() -> None:
    """An officer who looked at it all the same is not on the record, because nobody asked."""
    enough = MoveTo(Stage.APPROVED, ("злиття пул-реквесту",), (KOVAL,))
    assert step(REVIEWED) == step(REVIEWED, CHECK, approved_in_jira()) == enough


def test_whoever_has_a_commit_in_it_is_an_author_too() -> None:
    both = replace(REVIEWED, authors=frozenset({"i.bondar", "o.koval"}))
    assert step(both) == MoveTo(Stage.APPROVAL, (ENGINEER_MISSING,))


@pytest.mark.parametrize(
    ("issue", "approval_request"),
    [
        (ISSUE, REQUEST),
        (approved_in_jira("o.koval"), REQUEST),  # not an officer
        (approved_in_jira(entry=40), REQUEST),  # older than the request
        (approved_in_jira(), None),  # nobody was asked yet
        (approved_in_jira(), OLD_REQUEST),  # about another commit
    ],
)
def test_a_high_impact_needs_a_risk_officer_too(
    issue: Issue, approval_request: ApprovalRequest | None
) -> None:
    found = step(REVIEWED, HIGH, issue, approval_request)
    assert found == MoveTo(Stage.APPROVAL, (OFFICER_MISSING,), (KOVAL,))


def test_the_officer_and_the_engineer_are_enough_together_only() -> None:
    approved = approved_in_jira()
    assert step(OPEN, HIGH) == MoveTo(Stage.APPROVAL, (OFFICER_MISSING, ENGINEER_MISSING))
    assert step(OPEN, HIGH, approved) == MoveTo(Stage.APPROVAL, (ENGINEER_MISSING,), (OFFICER,))
    assert step(REVIEWED, HIGH, approved) == MoveTo(
        Stage.APPROVED, ("злиття пул-реквесту",), (OFFICER, KOVAL)
    )


def test_an_officer_does_not_approve_a_change_of_their_own() -> None:
    own = replace(REVIEWED, authors=frozenset({"n.shevchuk"}))
    found = step(own, HIGH, approved_in_jira())
    assert found == MoveTo(Stage.APPROVAL, (OFFICER_MISSING,), (KOVAL,))


def test_one_person_with_two_hats_counts_once() -> None:
    two_hats = POLICY.model_copy(update={"reviewers": frozenset({"n.shevchuk", "o.koval"})})
    check = HIGH.model_copy(update={"policy": two_hats})
    alone = replace(OPEN, approved_by=frozenset({"n.shevchuk"}))
    found = step(alone, check, approved_in_jira())
    assert found == MoveTo(Stage.APPROVAL, (ENGINEER_MISSING,), (OFFICER,))


def test_a_pull_request_that_is_gone_is_the_end() -> None:
    declined = replace(OPEN, is_open=False)
    assert step(declined, check=None) == MoveTo(Stage.DECLINED, ("пул-реквест відхилено",))
    for elsewhere in (replace(OPEN, goes_to_main=False), replace(MERGED, goes_to_main=False)):
        found = step(elsewhere, stage=Stage.APPROVED)
        assert found == MoveTo(Stage.DECLINED, ("пул-реквест іде не в основну гілку",))
    deleted = review(change(Stage.APPROVAL), None, None, IN_PRODUCTION, None)
    assert deleted == MoveTo(Stage.DECLINED, ("пул-реквест видалено",))


# --- a check gets old


def aged(days: float, pull_request: PullRequest, check: Check, issue: Issue | None = ISSUE) -> Step:
    production = replace(IN_PRODUCTION, now=NOON + timedelta(days=days))
    known = change(Stage.APPROVED, check=check)
    return review(known, pull_request, issue, production, REQUEST)


def test_a_check_is_repeated_after_a_week() -> None:
    assert aged(6.99, REVIEWED, CHECK) == MoveTo(Stage.APPROVED, ("злиття пул-реквесту",), (KOVAL,))
    assert aged(7, REVIEWED, CHECK) == RunCheck(SUBJECT)
    assert aged(7, REVIEWED, HIGH, approved_in_jira(entry=41)) == RunCheck(SUBJECT, 41)
    nameless = SUBJECT.model_copy(update={"issue": None})
    no_issue = CHECK.model_copy(update={"subject": nameless})
    assert aged(7, REVIEWED, no_issue, issue=None) == RunCheck(nameless)


def test_the_officer_approves_the_new_forecast() -> None:
    """The same rules, and other figures than the ones they have approved."""
    repeated = HIGH.updated(spent_approval=41)
    assert step(REVIEWED, repeated, approved_in_jira(entry=41)) == MoveTo(
        Stage.APPROVAL, (OFFICER_MISSING,), (KOVAL,)
    )
    assert step(REVIEWED, repeated, approved_in_jira(entry=42)) == MoveTo(
        Stage.APPROVED, ("злиття пул-реквесту",), (OFFICER, KOVAL)
    )


def test_a_merge_with_an_old_forecast_does_not_reach_the_bank() -> None:
    """A day more than before the merge: the desk may not have been there to repeat the check."""
    assert aged(7.99, MERGED, CHECK) == MakeRelease("merge", (KOVAL,))
    old = "прогноз застарів, потрібен новий пул-реквест"
    assert aged(8, MERGED, CHECK) == MoveTo(Stage.ABORTED, (old,))


# --- the merge


def test_a_merge_of_what_was_approved_becomes_a_release() -> None:
    assert step(MERGED, stage=Stage.APPROVED) == MakeRelease("merge", (KOVAL,))
    both = step(MERGED, HIGH, approved_in_jira(), stage=Stage.APPROVED)
    assert both == MakeRelease("merge", (OFFICER, KOVAL))


@pytest.mark.parametrize(
    ("pull_request", "check", "stage"),
    [
        (MERGED, None, Stage.CHECKING),
        (MERGED, CHECK, Stage.APPROVAL),  # past the required build
        (replace(MERGED, head="newer"), CHECK, Stage.APPROVED),  # another commit just before it
    ],
)
def test_what_is_merged_past_the_desk_does_not_reach_the_bank(
    pull_request: PullRequest, check: Check | None, stage: Stage
) -> None:
    past = "злито в обхід перевірки чи погодження, потрібен новий пул-реквест"
    assert step(pull_request, check, stage=stage) == MoveTo(Stage.ABORTED, (past,))


@pytest.mark.parametrize(
    ("approved_by", "check", "issue", "missing", "approvals"),
    [
        (set(), CHECK, ISSUE, ENGINEER_MISSING, ()),
        ({"o.koval"}, HIGH, ISSUE, OFFICER_MISSING, (KOVAL,)),  # the officer moved the issue back
        ({"o.koval"}, HIGH, None, OFFICER_MISSING, (KOVAL,)),  # somebody deleted the issue
        (set(), HIGH, approved_in_jira(), ENGINEER_MISSING, (OFFICER,)),
    ],
)
def test_an_approval_can_be_withdrawn_until_the_merge(
    approved_by: set[str],
    check: Check,
    issue: Issue | None,
    missing: str,
    approvals: tuple[Approval, ...],
) -> None:
    merged = replace(MERGED, approved_by=frozenset(approved_by))
    assert step(merged, check, issue, stage=Stage.APPROVED) == MoveTo(
        Stage.ABORTED, ("погодження відкликано до злиття", missing), approvals
    )


def test_what_was_merged_has_to_be_what_was_approved() -> None:
    rules = read_rules(FILES)
    check = CHECK.updated(digest=rules.digest)
    assert merged_rules(check, FILES) == rules
    others = "після злиття правила не ті, що погоджені, потрібен новий пул-реквест"
    for merged in (FILES | {"rules.yaml": FILES["rules.yaml"].replace("500", "501")}, {}):
        assert merged_rules(check, merged) == MoveTo(Stage.ABORTED, (others,))
    same_as_before = check.updated(subject=SUBJECT.updated(base=rules.digest))
    assert merged_rules(same_as_before, FILES) == MoveTo(
        Stage.DONE, ("самі правила не змінилися, викочувати нічого",)
    )


def test_a_record_refuses_a_field_that_it_does_not_have() -> None:
    with pytest.raises(ValidationError, match="stagee"):
        change(Stage.TEST).updated(stagee=Stage.DONE)
