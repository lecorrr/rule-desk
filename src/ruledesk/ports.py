"""What the desk needs from the outside, in its own words. The adapters provide it."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from typing import Protocol

from ruledesk.core.change import Change, DeliveryState, Rollout, Stage, Target
from ruledesk.core.flow import InForce, Issue, PullRequest
from ruledesk.core.model import RuleSet
from ruledesk.core.reading import Files, Problem
from ruledesk.core.replay import Comparison
from ruledesk.core.text import Blocks
from ruledesk.errors import RuleDeskError


class UnavailableError(RuleDeskError):
    """An outside system did not answer, or its answer says nothing. Later it may."""


class RejectedError(RuleDeskError):
    """An outside system understood the request and said no. Asking again will not help."""

    def __init__(self, message: str, status: int) -> None:
        super().__init__(message)
        self.status = status
        """As HTTP says it."""


class StaleChangeError(RuleDeskError):
    """Somebody saved the change after it was read. Read it again and start over."""


class SwitchRejectedError(RuleDeskError):
    """The bank's database did not switch the rules: others are in force than the desk thought."""


# --- the bank


@dataclass(frozen=True, slots=True)
class Span:
    """The documents that were decided under one switch."""

    decided: int
    first_day: date | None
    """In Kyiv, of the oldest of them."""
    first_submitted: datetime | None


class RuleStore(Protocol):
    """The rules in one database of the bank, and the way to switch them."""

    def in_force(self) -> InForce | None: ...

    def rules(self, digest: str) -> RuleSet: ...

    def switches(self) -> list[InForce]:
        """All there were, the first one first. The last one is in force."""

    def start(self, rules: RuleSet, reason: str) -> Rollout:
        """The first rules of an environment that has none."""

    def roll_out(self, release: int, rules: RuleSet, expected: str, reason: str) -> Rollout:
        """Puts a release in force in the place of `expected`. Can be repeated: it happens once."""

    def roll_back(self, release: int, rules: RuleSet, expected: str, reason: str) -> Rollout:
        """Puts `rules` in force again, which the release had replaced. Its own are `expected`."""


@dataclass(frozen=True, slots=True)
class Replay:
    """Which documents to decide again, and by which rules."""

    first: date
    last: date
    """Whole days in Kyiv, both included."""
    before: RuleSet
    after: RuleSet | None = None
    """None: compare `before` with what was really decided."""
    only_switch: int | None = None
    """Count only the documents that were decided under this switch."""


class Environment(RuleStore, Protocol):
    """A database of the bank, test or production, with the documents that were decided there."""

    def span(self, switch: int) -> Span: ...

    def first_day(self) -> date | None:
        """In Kyiv, of the oldest document that was decided."""

    def oldest_waiting(self) -> datetime | None:
        """When the oldest document without a decision was submitted."""

    def now(self) -> datetime:
        """The clock by which decisions and switches are dated."""

    def replay(self, what: Replay) -> Comparison:
        """See `core.replay.compare`."""


# --- the registry


@dataclass(frozen=True, slots=True)
class Event:
    """One step of a change."""

    id: int
    at: datetime
    stage: Stage
    summary: str
    issue_comment: Blocks | None
    """What the desk writes in the issue about it."""


@dataclass(frozen=True, slots=True)
class Delivery:
    """An update that a product has not got yet."""

    pull_request: int
    state: DeliveryState
    failures: int


class Registry(Protocol):
    def change(self, pull_request: int) -> Change | None: ...

    def changes(self, stages: Collection[Stage]) -> list[Change]: ...

    def releases(self, limit: int) -> list[Change]:
        """The changes that became a release, the latest first."""

    def save(self, change: Change, summary: str, issue_comment: Blocks | None) -> Change:
        """Writes the record and its event. Raises `StaleChangeError` when the record moved on."""

    def next_release(self) -> int: ...

    def save_rules(self, rules: RuleSet) -> None: ...

    def rules(self, digest: str) -> RuleSet | None: ...

    def events(self, pull_request: int, after: int) -> list[Event]: ...

    def delivery_state(self, pull_request: int, target: Target) -> DeliveryState: ...

    def pending_deliveries(self, target: Target) -> list[Delivery]:
        """What the product has to get now. The longest waiting come first."""

    def mark_delivered(
        self, pull_request: int, target: Target, revision: int, state: DeliveryState
    ) -> None: ...

    def mark_failed(
        self, pull_request: int, target: Target, error: str, wait_seconds: int
    ) -> None: ...

    def desk_lock(self) -> AbstractContextManager[DeskLock | None]:
        """The right to be the one desk that works. None: another desk has it."""


class DeskLock(Protocol):
    def check(self) -> None:
        """Raises when the lock is lost."""


# --- the products


class BuildState(StrEnum):
    RUNNING = "INPROGRESS"
    PASSED = "SUCCESSFUL"
    FAILED = "FAILED"


@dataclass(frozen=True, slots=True)
class Build:
    """One line in the list of builds of a commit. The desk has two: the check and the approval."""

    key: str
    name: str
    state: BuildState
    description: str
    url: str


@dataclass(frozen=True, slots=True)
class Report:
    """The result of a check beside the code, with every remark at its line."""

    title: str
    passed: bool
    details: str
    facts: Sequence[tuple[str, str]]
    problems: Sequence[Problem]
    remarks: Sequence[Problem]
    url: str


class CodeHost(Protocol):
    """Bitbucket, one repository."""

    def main(self) -> str:
        """The commit at the head of the main branch."""

    def open_pull_requests(self) -> list[int]: ...

    def pull_request(self, number: int) -> PullRequest | None:
        """None: it was deleted."""

    def files(self, commit: str) -> Files: ...

    def contains(self, commit: str, older: str) -> bool:
        """Whether `older` is `commit` or one of its ancestors."""

    def show_builds(self, commit: str, builds: Sequence[Build]) -> None: ...

    def show_report(self, commit: str, report: Report) -> None: ...

    def comment(self, number: int, blocks: Blocks, known: int | None) -> int:
        """Writes the one comment of the desk, or brings it up to date. Returns its id."""


class Tracker(Protocol):
    """Jira, one project."""

    def issue(self, key: str) -> Issue | None: ...

    def last_entry(self, key: str) -> int:
        """The number of the latest entry in the history of the issue. 0: it has none."""

    def comment(self, key: str, blocks: Blocks, mark: str) -> None:
        """Adds a comment, unless the issue has one with this mark already."""

    def move(self, key: str, stage: Stage) -> None:
        """Brings the issue to the status that belongs to the stage, if one does."""

    def report_incident(self, about: str, title: str, blocks: Blocks, mark: str) -> str:
        """An issue about a release that was rolled back. Returns its key, also when it exists."""


class Wiki(Protocol):
    """Confluence, one space."""

    def put_page(self, title: str, blocks: Blocks) -> str:
        """Creates the page or brings it up to date. Returns its id."""


class Addresses(Protocol):
    """Where people find things."""

    def pull_request(self, number: int) -> str: ...

    def issue(self, key: str) -> str: ...

    def page(self, page: str) -> str: ...


@dataclass(frozen=True, slots=True)
class Products:
    code: CodeHost
    tracker: Tracker
    wiki: Wiki
    addresses: Addresses
