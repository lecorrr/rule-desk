"""Before the merge: follows pull requests until they are merged or declined."""

from __future__ import annotations

from typing import Any

from ruledesk.core.change import BEFORE_MERGE, NOT_ENDED, UNDER_WAY, Change, Release, Stage, Target
from ruledesk.core.flow import (
    BEING_CHECKED,
    RELEASED,
    Issue,
    MakeRelease,
    MoveTo,
    Production,
    PullRequest,
    RunCheck,
    expected_base,
    holder_of,
    issue_key,
    merged_rules,
    review,
)
from ruledesk.desk.checking import Checker
from ruledesk.desk.loops import Round
from ruledesk.desk.records import Records
from ruledesk.ports import Environment, Products, Registry

_MAY_BE_OPEN = BEFORE_MERGE | {Stage.DECLINED}
"""A declined pull request can be opened again."""


class Reviewer:
    def __init__(
        self,
        products: Products,
        registry: Registry,
        production: Environment,
        checker: Checker,
        records: Records,
    ) -> None:
        self._code = products.code
        self._tracker = products.tracker
        self._registry = registry
        self._production = production
        self._checker = checker
        self._records = records
        self.round = Round(self._follow)

    def run_once(self) -> None:
        waiting = [change.pull_request for change in self._registry.changes(BEFORE_MERGE)]
        self.round.run(sorted({*self._code.open_pull_requests(), *waiting}))

    def _follow(self, number: int) -> None:
        change = self._registry.change(number)
        if change is not None and change.stage not in _MAY_BE_OPEN:
            return
        pull_request = self._code.pull_request(number)
        if pull_request is not None:
            change = change or self._records.new_change(
                number, pull_request.title, pull_request.author, pull_request.head
            )
        if change is None:
            return  # deleted before the desk saw it
        self._step(change, pull_request)

    def _step(self, change: Change, pull_request: PullRequest | None) -> None:
        issue = self._issue(change, pull_request)
        production = self._now_in_production(for_emergency=issue is not None and issue.is_emergency)
        request = self._registry.delivery_state(change.pull_request, Target.JIRA).approval_request
        now = _now(pull_request, issue)
        step = review(change, pull_request, issue, production, request)
        if isinstance(step, RunCheck):
            change = self._records.move(change, BEING_CHECKED, check=None, approvals=(), **now)
            check = self._checker.check(change, step.subject)
            change = change.updated(check=check.updated(spent_approval=step.spent_approval))
            step = review(change, pull_request, issue, production, request)
        match step:
            case MoveTo():
                self._records.move(change, step, approvals=step.approvals, **now)
            case MakeRelease():
                self._release(change, step, now)
            case _:
                raise TypeError(f"no such step before a merge: {step}")

    def _issue(self, change: Change, pull_request: PullRequest | None) -> Issue | None:
        """None too when the issue belongs to another pull request."""
        key = issue_key(pull_request.title) if pull_request else None
        if key is None or holder_of(key, self._registry.changes(NOT_ENDED), change) is not None:
            return None
        return self._tracker.issue(key)

    def _now_in_production(self, *, for_emergency: bool) -> Production:
        in_force = self._production.in_force()
        if in_force is None:
            raise LookupError("production has no rules in force")
        under_way = self._registry.changes(UNDER_WAY)
        base = expected_base(under_way, in_force.digest, for_emergency=for_emergency)
        return Production(base, self._production.now())

    def _release(self, change: Change, step: MakeRelease, now: dict[str, Any]) -> None:
        if change.check is None:
            raise ValueError(f"pull request {change.pull_request} was never checked")
        merged = merged_rules(change.check, self._code.files(step.commit))
        if isinstance(merged, MoveTo):
            self._records.move(change, merged, approvals=step.approvals, **now)
            return
        self._registry.save_rules(merged)
        release = Release(
            number=self._registry.next_release(),
            commit=step.commit,
            digest=merged.digest,
            base=change.check.subject.base,
        )
        self._records.move(change, RELEASED, approvals=step.approvals, release=release, **now)


def _now(pull_request: PullRequest | None, issue: Issue | None) -> dict[str, Any]:
    """What the pull request says about itself. A deleted one says nothing any more."""
    if pull_request is None:
        return {}
    return {
        "issue": issue.key if issue else None,
        "title": pull_request.title,
        "author": pull_request.author,
        "head": pull_request.head,
    }
