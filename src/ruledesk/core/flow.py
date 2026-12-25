"""The next step of a change. Nothing is done here: the desk asks, carries out, and asks again.

A step may be asked for twice, because the desk can be killed after doing it and before writing that
down. So every step is something that can be done again without harm.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from ruledesk.core.change import (
    UNDER_WAY,
    Approval,
    ApprovalRequest,
    Change,
    Check,
    Role,
    Stage,
    Subject,
)
from ruledesk.core.model import RuleSet
from ruledesk.core.reading import Files, UnreadableError, read_rules

# --- what the products say


@dataclass(frozen=True, slots=True)
class PullRequest:
    id: int
    title: str
    author: str
    authors: frozenset[str]
    """Everybody who has a commit in it, and the author."""
    head: str
    main: str
    is_open: bool
    merge_commit: str | None
    """None while it is open, and when it was declined."""
    approved_by: frozenset[str]
    """Who approved exactly this head."""


@dataclass(frozen=True, slots=True)
class IssueApproval:
    login: str
    entry: int
    """Its number in the history of the issue, which only grows."""


@dataclass(frozen=True, slots=True)
class Issue:
    key: str
    is_emergency: bool
    approval: IssueApproval | None
    """The last move to the approved status, as long as the issue is still there."""


# --- steps


@dataclass(frozen=True, slots=True)
class RunCheck:
    subject: Subject


@dataclass(frozen=True, slots=True)
class MoveTo:
    """Nothing to do, only the record changes: where the change stands and what it waits for."""

    stage: Stage
    waiting_for: tuple[str, ...] = ()
    approvals: tuple[Approval, ...] = ()


@dataclass(frozen=True, slots=True)
class MakeRelease:
    commit: str
    approvals: tuple[Approval, ...]


@dataclass(frozen=True, slots=True)
class RollOutToTest:
    pass


@dataclass(frozen=True, slots=True)
class RollOutToProduction:
    pass


@dataclass(frozen=True, slots=True)
class RollBack:
    reasons: tuple[str, ...]


type Step = RunCheck | MoveTo | MakeRelease | RollOutToTest | RollOutToProduction | RollBack


# --- before the merge

_ISSUE_KEY = re.compile(r"\s*\[?([A-Z][A-Z0-9_]+-[1-9]\d*)\b")


def issue_key(title: str) -> str | None:
    """`RULE-12 Raise the limit` belongs to RULE-12."""
    match = _ISSUE_KEY.match(title)
    return match.group(1) if match else None


def expected_base(changes: Iterable[Change], in_force: str) -> str:
    """The rules that will be in force in production right before the next release.

    A change that was rolled back does not count, although its rules are still on the main branch.
    The next change brings them along, and its check has to show that.
    """
    coming = [c.release for c in changes if c.stage in UNDER_WAY and c.release is not None]
    return max(coming, key=lambda release: release.number).digest if coming else in_force


def review(
    change: Change,
    pull_request: PullRequest | None,
    issue: Issue | None,
    base: str,
    request: ApprovalRequest | None,
) -> Step:
    """The next step of a change that has no release yet. Without a pull request: it was deleted."""
    if pull_request is None:
        return MoveTo(Stage.DECLINED, ("пул-реквест видалено",))
    if not pull_request.is_open and pull_request.merge_commit is None:
        return MoveTo(Stage.DECLINED, ("пул-реквест відхилено",))
    if pull_request.is_open:
        subject = Subject(
            issue=issue.key if issue else None,
            commit=pull_request.head,
            main=pull_request.main,
            base=base,
            is_emergency=issue is not None and issue.is_emergency,
        )
        if change.check is None or change.check.subject != subject:
            return RunCheck(subject)
        return _approve(change.check, pull_request, issue, request)
    return _merged(change, pull_request, issue, request)


def _approve(
    check: Check, pull_request: PullRequest, issue: Issue | None, request: ApprovalRequest | None
) -> MoveTo:
    if not check.passed:
        return MoveTo(Stage.CHECKING, ("виправлень, бо перевірка знайшла помилки",))
    approvals, missing = approvals_of(check, pull_request, issue, request)
    if missing:
        return MoveTo(Stage.APPROVAL, missing, approvals)
    return MoveTo(Stage.APPROVED, ("злиття пул-реквесту",), approvals)


def _merged(
    change: Change, pull_request: PullRequest, issue: Issue | None, request: ApprovalRequest | None
) -> Step:
    """Only what the desk itself has let through goes on. Whoever may merge past a required build
    may do so, but the rules do not reach the bank that way."""
    check = change.check
    let_through = change.stage is Stage.APPROVED
    if check is None or not let_through or check.subject.commit != pull_request.head:
        why = "злито в обхід перевірки чи погодження, потрібен новий пул-реквест"
        return MoveTo(Stage.ABORTED, (why,))
    approvals, missing = approvals_of(check, pull_request, issue, request)
    if missing:
        return MoveTo(Stage.ABORTED, ("погодження відкликано до злиття", *missing), approvals)
    if pull_request.merge_commit is None:
        raise ValueError("a merged pull request has a merge commit")
    return MakeRelease(pull_request.merge_commit, approvals)


def approvals_of(
    check: Check, pull_request: PullRequest, issue: Issue | None, request: ApprovalRequest | None
) -> tuple[tuple[Approval, ...], tuple[str, ...]]:
    """Who approved, and whose approval is missing. Nobody approves a change of their own, and
    nobody counts twice."""
    if check.policy is None:
        raise ValueError("a check that passed has a policy")
    approvals, missing = [], []
    officer = _officer(check, pull_request, issue, request) if check.why_high else None
    if officer is not None:
        approvals.append(Approval(login=officer, role=Role.RISK_OFFICER))
    elif check.why_high:
        missing.append("погодження ризик-офіцера в Jira")
    others = check.policy.reviewers - pull_request.authors - {officer}
    reviewers = sorted(others & pull_request.approved_by)
    approvals += [Approval(login=login, role=Role.REVIEWER) for login in reviewers]
    if not reviewers:
        missing.append("погодження другого інженера в Bitbucket")
    return tuple(approvals), tuple(missing)


def _officer(
    check: Check, pull_request: PullRequest, issue: Issue | None, request: ApprovalRequest | None
) -> str | None:
    """A move to the approved status counts when it answers the request about this check."""
    if check.policy is None or issue is None or issue.approval is None or request is None:
        return None
    if request.subject != check.subject or issue.approval.entry <= request.entry:
        return None
    login = issue.approval.login
    allowed = check.policy.risk_officers - pull_request.authors
    return login if login in allowed else None


def merged_rules(check: Check, files: Files) -> RuleSet | MoveTo:
    """The rules to roll out, or the end of a change whose merge gives nothing to roll out.

    `files` are those of the merge commit. Only what was checked and approved may go on.
    """
    try:
        rules = read_rules(files)
    except UnreadableError:
        rules = None
    if rules is None or rules.digest != check.digest:
        why = "після злиття правила не ті, що погоджені, потрібен новий пул-реквест"
        return MoveTo(Stage.ABORTED, (why,))
    if not check.changes_rules:
        return MoveTo(Stage.DONE, ("самі правила не змінилися, викочувати нічого",))
    return rules


# --- after the merge


def is_emergency(change: Change) -> bool:
    return change.check is not None and change.check.subject.is_emergency
