"""What the desk remembers about a change to the rules, from its first check to its end."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Self

from pydantic import BaseModel, ConfigDict, Field

from ruledesk.core.policy import Impact, Policy
from ruledesk.core.reading import Problem


class Stage(StrEnum):
    CHECKING = "checking"
    APPROVAL = "approval"
    APPROVED = "approved"
    TEST = "test"
    SCHEDULED = "scheduled"
    WATCH = "watch"
    DONE = "done"
    ROLLED_BACK = "rolled_back"
    DECLINED = "declined"
    ABORTED = "aborted"


BEFORE_MERGE = frozenset({Stage.CHECKING, Stage.APPROVAL, Stage.APPROVED})
UNDER_WAY = frozenset({Stage.TEST, Stage.SCHEDULED, Stage.WATCH})
NOT_ENDED = BEFORE_MERGE | UNDER_WAY
FINISHED = frozenset(Stage) - NOT_ENDED


class _Record(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", arbitrary_types_allowed=True)

    def updated(self, **fields: Any) -> Self:
        """A copy with these fields changed. A field that does not exist is refused."""
        return type(self).model_validate(dict(self) | fields)


class Subject(_Record):
    """What a check is about. When any of it changes, the check says nothing any more."""

    issue: str | None
    """The issue in Jira that the pull request belongs to, if there is one."""
    commit: str
    """The head of the pull request."""
    main: str
    """The head of the main branch, where the policy comes from."""
    base: str
    """The digest of the rules that will be in force right before this change."""
    is_emergency: bool


class Check(_Record):
    subject: Subject
    digest: str | None = None
    """The rules at the head of the pull request. None: they could not be read."""
    problems: tuple[Problem, ...] = ()
    """Any of these stops the change."""
    remarks: tuple[Problem, ...] = ()
    impact: Impact | None = None
    why_high: tuple[str, ...] = ()
    policy: Policy | None = None
    """The policy on the main branch, which this change has to follow to the end."""
    checked_at: datetime
    spent_approval: int | None = Field(default=None, exclude_if=lambda entry: entry is None)
    """The officer's approval of the same content, by its number in the history of the issue, that
    was given to an older forecast. Only a later one counts."""

    @property
    def passed(self) -> bool:
        return not self.problems

    @property
    def days(self) -> int | None:
        """How many days the forecast covers."""
        if self.impact is None or self.policy is None:
            return None
        return self.impact.days or self.policy.replay.days

    @property
    def changes_rules(self) -> bool:
        return self.digest != self.subject.base


class Role(StrEnum):
    REVIEWER = "reviewer"
    RISK_OFFICER = "risk_officer"


class Approval(_Record):
    login: str
    role: Role


class Rollout(_Record):
    """One environment got the rules of a release."""

    switch: int
    """The number of the switch in that environment, by which its decisions are recognised."""
    previous: str
    """The digest that was in force before."""
    since: datetime


class Release(_Record):
    number: int
    commit: str
    digest: str
    base: str
    test: Rollout | None = None
    production: Rollout | None = None


class Change(_Record):
    pull_request: int
    issue: str | None
    title: str
    author: str
    head: str
    """The commit at the head of the pull request."""
    stage: Stage = Stage.CHECKING
    waiting_for: tuple[str, ...] = ()
    """For people: what has to happen before it moves on. In a final stage: why it ended there."""
    check: Check | None = None
    approvals: tuple[Approval, ...] = ()
    release: Release | None = None
    opened_at: datetime
    updated_at: datetime
    revision: int = 0
    """Counts the times this record was saved."""

    @property
    def is_emergency(self) -> bool:
        return self.check is not None and self.check.subject.is_emergency


class Target(StrEnum):
    """The products that show a change, in this order: the others link to the page in Confluence."""

    CONFLUENCE = "confluence"
    BITBUCKET = "bitbucket"
    JIRA = "jira"


class ApprovalRequest(_Record):
    """The desk asked in Jira for the approval of a check."""

    subject: Subject
    entry: int
    """The history of the issue up to here is older than the request."""


class DeliveryState(_Record):
    """What one product has got about one change, so that the desk writes nothing twice."""

    page: str | None = None
    """Confluence: the page of the change."""
    comment: int | None = None
    """Bitbucket: the comment that is kept up to date."""
    event: int = 0
    """Jira: the last event that the issue has a comment for."""
    approval_request: ApprovalRequest | None = None
    incident: str | None = None
    """Jira: the issue about the release that was rolled back."""
