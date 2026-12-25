"""The next step of a change. Nothing is done here: the desk asks, carries out, and asks again.

A step may be asked for twice, because the desk can be killed after doing it and before writing that
down. So every step is something that can be done again without harm.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta

from ruledesk.core.change import (
    BEFORE_MERGE,
    FINISHED,
    UNDER_WAY,
    Approval,
    ApprovalRequest,
    Change,
    Check,
    Release,
    Role,
    Rollout,
    Stage,
    Subject,
)
from ruledesk.core.model import KYIV, RuleSet
from ruledesk.core.policy import POLICY_FILE, Policy
from ruledesk.core.reading import Files, UnreadableError, read_rules
from ruledesk.core.text import documents, of_documents
from ruledesk.core.watching import Judgement, Verdict
from ruledesk.errors import RuleDeskError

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
    goes_to_main: bool
    """Whoever opened it can redirect it to another branch until it is merged."""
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


@dataclass(frozen=True, slots=True)
class InForce:
    """The rules in force in an environment: the last switch there."""

    switch: int
    digest: str
    previous: str | None
    """The digest that was in force before. The first rules of an environment have none."""
    release: int | None
    """The release that this switch rolled out."""
    rolled_back: int | None
    """The release that this switch rolled back. The first rules have neither of the two."""
    reason: str
    since: datetime


# --- steps


@dataclass(frozen=True, slots=True)
class RunCheck:
    subject: Subject
    spent_approval: int | None = None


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

BEING_CHECKED = MoveTo(Stage.CHECKING, ("результату перевірки",))
RELEASED = MoveTo(Stage.TEST, ("тестового середовища",))


# --- before the merge

_ISSUE_KEY = re.compile(r"\s*\[?([A-Z][A-Z0-9_]+-[1-9]\d*)\b")


def issue_key(title: str) -> str | None:
    """`RULE-12 Raise the limit` belongs to RULE-12."""
    match = _ISSUE_KEY.match(title)
    return match.group(1) if match else None


def holder_of(key: str, changes: Iterable[Change], own: Change) -> int | None:
    """The other pull request that this issue belongs to, if there is one.

    An approval in Jira is about an issue, and says nothing about which pull request was meant. So
    an issue has one at a time, the first that came. `changes` are those that have not ended.
    """
    others = [c for c in changes if c.issue == key and c.pull_request != own.pull_request]
    if own.issue == key:  # two that were let in before there was this rule
        others = [c for c in others if c.stage in UNDER_WAY or c.pull_request < own.pull_request]
    return min((c.pull_request for c in others), default=None)


def expected_base(changes: Iterable[Change], in_force: str) -> str:
    """The rules that will be in force in production right before the next release.

    A change that was rolled back does not count, although its rules are still on the main branch.
    The next change brings them along, and its check has to show that.
    """
    coming = [c.release for c in changes if c.stage in UNDER_WAY and c.release is not None]
    return max(coming, key=lambda release: release.number).digest if coming else in_force


CHECK_LASTS = timedelta(days=7)
"""Clients change, and a forecast from an old month says little about the next days."""
_AND_AT_THE_MERGE = CHECK_LASTS + timedelta(days=1)
"""The desk may have been down when the check got too old, and nobody could see that it was."""


@dataclass(frozen=True, slots=True)
class Production:
    """What a check depends on."""

    base: str
    """The rules that will be in force right before the next release."""
    now: datetime


def review(
    change: Change,
    pull_request: PullRequest | None,
    issue: Issue | None,
    production: Production,
    request: ApprovalRequest | None,
) -> Step:
    """The next step of a change that has no release yet. Without a pull request: it was deleted."""
    if pull_request is None:
        return MoveTo(Stage.DECLINED, ("пул-реквест видалено",))
    if not pull_request.goes_to_main:
        return MoveTo(Stage.DECLINED, ("пул-реквест іде не в основну гілку",))
    if pull_request.is_open:
        return _open(change, pull_request, issue, production, request)
    if pull_request.merge_commit is None:
        return MoveTo(Stage.DECLINED, ("пул-реквест відхилено",))
    return _merged(change, pull_request, issue, production, request)


def _open(
    change: Change,
    pull_request: PullRequest,
    issue: Issue | None,
    production: Production,
    request: ApprovalRequest | None,
) -> RunCheck | MoveTo:
    subject = Subject(
        issue=issue.key if issue else None,
        commit=pull_request.head,
        main=pull_request.main,
        base=production.base,
        is_emergency=issue is not None and issue.is_emergency,
    )
    check = change.check
    if check is None or check.subject != subject:
        return RunCheck(subject)
    if production.now - check.checked_at >= CHECK_LASTS:
        approval = issue.approval if issue else None
        return RunCheck(subject, spent_approval=approval.entry if approval else None)
    return _approve(check, pull_request, issue, request)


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
    change: Change,
    pull_request: PullRequest,
    issue: Issue | None,
    production: Production,
    request: ApprovalRequest | None,
) -> Step:
    """Only what the desk itself has let through goes on. Whoever may merge past a required build
    may do so, but the rules do not reach the bank that way."""
    check = change.check
    let_through = change.stage is Stage.APPROVED
    if check is None or not let_through or check.subject.commit != pull_request.head:
        why = "злито в обхід перевірки чи погодження, потрібен новий пул-реквест"
        return MoveTo(Stage.ABORTED, (why,))
    if production.now - check.checked_at >= _AND_AT_THE_MERGE:
        return MoveTo(Stage.ABORTED, ("прогноз застарів, потрібен новий пул-реквест",))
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
    asked = max(request.entry, check.spent_approval or 0)
    if request.subject != check.subject or issue.approval.entry <= asked:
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


@dataclass(frozen=True, slots=True)
class Trial:
    """How the release does on test."""

    decided: int
    unproven: int
    """Documents that the engine on test decided otherwise than a replay does."""


def displaced(rollout: Rollout, in_force: InForce, where: str) -> MoveTo | None:
    """The end of a change when somebody switched the rules past the desk. None: they are still in
    force. A rollback is no such case, see `rolled_back`."""
    if in_force.switch == rollout.switch:
        return None
    return MoveTo(Stage.ABORTED, (f"{where} діють уже інші правила: {in_force.reason}",))


def rolled_back(changes: Iterable[Change], in_force: InForce) -> tuple[Change, MoveTo] | None:
    """The change whose release was rolled back, if its record does not say so yet.

    The database of the bank is where rules are rolled back: by the desk, or by a person with a
    command that works without the desk. The record follows.
    """
    for change in changes:
        release = change.release
        if release is None or release.number != in_force.rolled_back:
            continue
        if change.stage is not Stage.ROLLED_BACK:
            return change, MoveTo(Stage.ROLLED_BACK, (in_force.reason,))
    return None


class CannotAbortError(RuleDeskError):
    """Says to the person who tried what they can do instead."""


def aborted_by_hand(change: Change, why: str) -> MoveTo:
    """The end that a person gives to a change that is merged and not yet in production."""
    if change.stage in BEFORE_MERGE:
        raise CannotAbortError("ще не злито: відхиліть пул-реквест у Bitbucket")
    if change.stage is Stage.WATCH:
        raise CannotAbortError("правила вже у проді: їх повертає `rule-desk rollback`")
    if change.stage in FINISHED:
        raise CannotAbortError("уже закінчилося")
    return MoveTo(Stage.ABORTED, (f"зупинено вручну: {why}",))


def aborted_too_late(changes: Iterable[Change], in_force: InForce) -> Change | None:
    """The change that a person aborted in the very moment in which its rules went out. Nobody would
    watch them any more, and nobody wants them there."""
    for change in changes:
        release = change.release
        if release is not None and release.number == in_force.release:
            return change if change.stage is Stage.ABORTED else None
    return None


def has_drifted(switches: Iterable[InForce], changes: Iterable[Change]) -> bool:
    """Whether production has other rules now than the first ones and the releases account for.
    Whoever has the password of the desk can put some there, without a check and an approval.

    `switches` are all there were, the first one first.
    """
    ours = {change.release.number: change.release.digest for change in changes if change.release}
    in_force = expected = None
    replaced: dict[int, str | None] = {}
    for switch in switches:
        in_force = switch.digest
        if switch.release is not None:
            if ours.get(switch.release) == in_force:
                replaced[switch.release] = expected
                expected = in_force
        elif switch.rolled_back is None:
            expected = in_force  # the first rules
        else:
            expected = replaced.get(switch.rolled_back, expected)
    return in_force != expected


def ahead_of(change: Change, changes: Iterable[Change]) -> list[Change]:
    """The releases before this one that have not come to their end, the oldest first."""
    earlier = [
        (other.release.number, other)
        for other in changes
        if other.stage in UNDER_WAY and other.release is not None
    ]
    own = _release(change).number
    return [other for number, other in sorted(earlier, key=lambda pair: pair[0]) if number < own]


def on_test(change: Change, ahead: Iterable[Change], trial: Trial | None) -> Step:
    """`trial` is None until the release is in force on test."""
    before = next((other for other in ahead if other.stage is Stage.TEST), None)
    if trial is None:
        if before is not None:
            return MoveTo(Stage.TEST, (f"тестового середовища, там зараз {before.issue}",))
        return RollOutToTest()
    if trial.unproven:
        why = f"рушій на тесті вирішив не за правилами: {documents(trial.unproven)}"
        return MoveTo(Stage.ABORTED, (why,))
    if trial.decided < _policy(change).test.documents:
        return on_trial(change)
    return MoveTo(Stage.SCHEDULED, ("вікна для змін у проді",))


def on_trial(change: Change) -> MoveTo:
    wanted = _policy(change).test.documents
    return MoveTo(Stage.TEST, (f"{of_documents(wanted)} без розбіжностей із правилами",))


def to_production(
    change: Change, ahead: list[Change], in_force: InForce, policy: Policy, now: datetime
) -> Step:
    """`policy` is the one on the main branch now: a freeze can be announced after the merge."""
    if ahead:
        return MoveTo(Stage.SCHEDULED, (f"кінця попередньої зміни, {ahead[0].issue}",))
    release = _release(change)
    if in_force.release == release.number:
        return RollOutToProduction()  # it was done, only not written down
    if in_force.digest == release.digest:
        return MoveTo(Stage.DONE, ("саме ці правила в проді вже діють",))
    if in_force.digest != release.base:
        why = "у проді діють не ті правила, з якими порівнювали, потрібен новий пул-реквест"
        return MoveTo(Stage.ABORTED, (why,))
    return _wait_for_window(change, policy, now)


def is_emergency(change: Change) -> bool:
    return change.check is not None and change.check.subject.is_emergency


def without_policy(change: Change) -> MoveTo:
    """The policy on the main branch cannot be read, so nobody knows whether there is a freeze."""
    return MoveTo(change.stage, (f"{POLICY_FILE} без помилок в основній гілці",))


def _wait_for_window(change: Change, policy: Policy, now: datetime) -> Step:
    if is_emergency(change):
        return RollOutToProduction()
    opening = policy.next_opening(now)
    if opening == now:
        return RollOutToProduction()
    if opening is None:
        return MoveTo(Stage.SCHEDULED, ("вікна для змін, якого немає в політиці на рік уперед",))
    at = f"{opening.astimezone(KYIV):%d.%m.%Y %H:%M}"
    return MoveTo(Stage.SCHEDULED, (f"вікна для змін у проді, {at}",))


def in_production(change: Change, judgement: Judgement) -> Step:
    if judgement.verdict is Verdict.ROLL_BACK:
        return RollBack(judgement.reasons)
    if judgement.verdict is Verdict.KEEP:
        return MoveTo(Stage.DONE, ("усе пішло за прогнозом",))
    return under_watch(change)


def under_watch(change: Change) -> MoveTo:
    watch = _policy(change).watch
    still = f"{watch.minutes} хв і {of_documents(watch.documents)} без несподіванок"
    return MoveTo(Stage.WATCH, (still,))


def _release(change: Change) -> Release:
    if change.release is None:
        raise ValueError(f"pull request {change.pull_request} has no release")
    return change.release


def _policy(change: Change) -> Policy:
    if change.check is None or change.check.policy is None:
        raise ValueError(f"pull request {change.pull_request} was never checked")
    return change.check.policy
