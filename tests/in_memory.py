"""The bank and the registry without Oracle, for tests that try thousands of ways through the desk.

`tests/contract` runs the same tests against these and against the real ones.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from typing import Any

from samples import NOON

from ruledesk.core.change import Change, DeliveryState, Rollout, Stage, Target
from ruledesk.core.deciding import Case, Decider, Posted
from ruledesk.core.flow import InForce
from ruledesk.core.model import Action, Document, Facts, RuleSet, read_content
from ruledesk.core.replay import Comparison, PastDecision, compare
from ruledesk.core.text import Blocks
from ruledesk.engine.batch import Waiting, Work, decide
from ruledesk.ports import Delivery, Event, Replay, Span, StaleChangeError, SwitchRejectedError


@dataclass(slots=True)
class Clock:
    at: datetime = NOON

    def __call__(self) -> datetime:
        return self.at

    def forward(self, **span: float) -> None:
        self.at += timedelta(**span)


# --- the bank


class InMemoryBank:
    """An environment with an engine that decides when it is told to."""

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self._switches: list[InForce] = []
        self._rules: dict[str, RuleSet] = {}
        self.documents: list[Document] = []
        self.waiting: list[Document] = []
        self.history: defaultdict[str, list[PastDecision]] = defaultdict(list)
        """Of each client."""
        self._known_payees: dict[tuple[str, str], datetime] = {}

    # --- rules

    def in_force(self) -> InForce | None:
        return self._switches[-1] if self._switches else None

    def switches(self) -> list[InForce]:
        return list(self._switches)

    def rules(self, digest: str) -> RuleSet:
        if digest not in self._rules:
            raise LookupError(f"no rule set {digest[:12]} here")
        return self._rules[digest]

    def start(self, rules: RuleSet, reason: str) -> Rollout:
        return self._switch(rules, None, reason, release=None, rolled_back=None)

    def roll_out(self, release: int, rules: RuleSet, expected: str, reason: str) -> Rollout:
        return self._switch(rules, expected, reason, release=release, rolled_back=None)

    def roll_back(self, release: int, rules: RuleSet, expected: str, reason: str) -> Rollout:
        return self._switch(rules, expected, reason, release=None, rolled_back=release)

    def _switch(
        self, rules: RuleSet, expected: str | None, reason: str, **kind: int | None
    ) -> Rollout:
        done = next((s for s in self._switches if _kind(s) == kind and any(kind.values())), None)
        if done is None:
            current = self.in_force()
            digest = current.digest if current else None
            if digest != expected:
                raise SwitchRejectedError("other rules are in force than expected")
            rolled_back = kind["rolled_back"]
            if rolled_back is not None and rules.digest != self._replaced_by(rolled_back):
                raise SwitchRejectedError("the release has replaced other rules")
            self._rules[rules.digest] = rules
            number = len(self._switches) + 1
            done = InForce(number, rules.digest, digest, **kind, reason=reason, since=self.clock.at)
            self._switches.append(done)
        elif done.digest != rules.digest:
            raise SwitchRejectedError("this release was already switched to other rules")
        return Rollout(switch=done.switch, previous=done.previous or done.digest, since=done.since)

    def lose_rules(self) -> None:
        """What a new database looks like to the desk."""
        self._switches.clear()

    def _replaced_by(self, release: int) -> str | None:
        return next((s.previous for s in self._switches if s.release == release), None)

    # --- documents

    def send(self, *documents: Document) -> list[int]:
        """New documents. Returns their ids."""
        first = len(self.documents) + 1
        sent = [replace(one, id=number) for number, one in enumerate(documents, start=first)]
        self.documents += sent
        self.waiting += sent
        return [document.id for document in sent]

    def decide_all(self) -> None:
        """What the engine does, with its own function."""
        current = self.in_force()
        if current is None:
            raise LookupError("no rules")
        decider = Decider(self.rules(current.digest))
        by_client = defaultdict(list)
        for document in self.waiting:
            by_client[document.client_code].append(Waiting(document, self._facts(document)))
        for client, waiting in by_client.items():
            past = self.history[client]
            work = Work(client, len(past), current.switch, current.digest, self.clock.at,
                        waiting, _totals(past))  # fmt: skip
            outcome = decide(work, decider)
            for one, made in zip(waiting, outcome.decisions, strict=True):
                case = Case(one.document, made.facts)
                past.append(PastDecision(case, made.decision, current.switch))
            self._known_payees |= {(client, payee): self.clock.at for payee in outcome.new_payees}
        self.waiting.clear()

    def _facts(self, document: Document) -> Facts:
        payment = (document.client_code, document.payee_iban, document.amount)
        same = [
            one.submitted_at
            for one in self.documents[: document.id - 1]
            if (one.client_code, one.payee_iban, one.amount) == payment
        ]
        return Facts(
            payee_paid_since=self._known_payees.get((document.client_code, document.payee_iban)),
            same_payment_at=same[-1] if same else None,
        )

    def _past(self) -> Iterator[PastDecision]:
        for client in sorted(self.history):
            yield from self.history[client]

    def span(self, switch: int) -> Span:
        cases = [past.case for past in self._past() if past.switch == switch]
        return Span(
            decided=len(cases),
            first_day=min((case.day for case in cases), default=None),
            first_submitted=min((case.document.submitted_at for case in cases), default=None),
        )

    def first_day(self) -> date | None:
        return min((past.case.day for past in self._past()), default=None)

    def oldest_waiting(self) -> datetime | None:
        return min((document.submitted_at for document in self.waiting), default=None)

    def now(self) -> datetime:
        return self.clock.at

    def replay(self, what: Replay) -> Comparison:
        return compare(
            (past for past in self._past() if what.first <= past.case.day <= what.last),
            {switch.switch: Decider(self.rules(switch.digest)) for switch in self._switches},
            Decider(what.before),
            Decider(what.after) if what.after else None,
            what.only_switch,
        )


def _kind(switch: InForce) -> dict[str, int | None]:
    return {"release": switch.release, "rolled_back": switch.rolled_back}


def _totals(past: list[PastDecision]) -> dict[date, Posted]:
    totals: dict[date, Posted] = {}
    for one in past:
        if one.decision.action is Action.POST:
            so_far = totals.get(one.case.day, Posted())
            totals[one.case.day] = so_far.plus(one.case.document.amount)
    return totals


# --- the registry


@dataclass(frozen=True, slots=True)
class _Row:
    """Of the table `deliveries`."""

    revision: int = 0
    state: DeliveryState = field(default_factory=DeliveryState)
    failures: int = 0
    not_before: datetime | None = None


class InMemoryRegistry:
    def __init__(self, clock: Clock) -> None:
        self._clock = clock
        self._changes: dict[int, Change] = {}
        self._events: defaultdict[int, list[Event]] = defaultdict(list)
        self._deliveries: dict[tuple[int, Target], _Row] = {}
        self._rules: dict[str, str] = {}
        self._last_event = 0
        self._last_release = 0
        self._is_locked = False

    def change(self, pull_request: int) -> Change | None:
        return self._changes.get(pull_request)

    def changes(self, stages: Collection[Stage]) -> list[Change]:
        found = [change for change in self._changes.values() if change.stage in stages]
        return sorted(found, key=lambda change: change.pull_request)

    def releases(self, limit: int) -> list[Change]:
        found = [(c.release.number, c) for c in self._changes.values() if c.release is not None]
        return [change for _, change in sorted(found, key=lambda pair: -pair[0])[:limit]]

    def save(self, change: Change, summary: str, issue_comment: Blocks | None) -> Change:
        known = self._changes.get(change.pull_request)
        if (known.revision if known else 0) != change.revision:
            raise StaleChangeError(f"pull request {change.pull_request} was saved by somebody else")
        others = [c for number, c in self._changes.items() if number != change.pull_request]
        if change.stage is Stage.WATCH and any(c.stage is Stage.WATCH for c in others):
            raise ValueError("production has room for one watch")
        # What a database would do: only what can be written as text is remembered.
        text = change.updated(revision=change.revision + 1).model_dump_json()
        saved = Change.model_validate_json(text)
        self._changes[change.pull_request] = saved
        self._last_event += 1
        event = Event(self._last_event, change.updated_at, change.stage, summary, issue_comment)
        self._events[change.pull_request].append(event)
        if known is None:
            self._deliveries |= {(change.pull_request, target): _Row() for target in Target}
        return saved

    def next_release(self) -> int:
        self._last_release += 1
        return self._last_release

    def save_rules(self, rules: RuleSet) -> None:
        self._rules[rules.digest] = rules.content

    def rules(self, digest: str) -> RuleSet | None:
        return read_content(self._rules[digest], digest) if digest in self._rules else None

    def events(self, pull_request: int, after: int) -> list[Event]:
        return [event for event in self._events[pull_request] if event.id > after]

    def delivery_state(self, pull_request: int, target: Target) -> DeliveryState:
        return self._deliveries.get((pull_request, target), _Row()).state

    def pending_deliveries(self, target: Target) -> list[Delivery]:
        found = [
            (row.not_before or datetime.min.replace(tzinfo=UTC), number, row)
            for (number, to), row in self._deliveries.items()
            if to is target and row.revision < self._changes[number].revision
            if row.not_before is None or row.not_before <= self._clock.at
        ]
        found.sort(key=lambda one: one[:2])
        return [Delivery(number, row.state, row.failures) for _, number, row in found]

    def mark_delivered(
        self, pull_request: int, target: Target, revision: int, state: DeliveryState
    ) -> None:
        if self._deliveries[pull_request, target].revision <= revision:
            state = DeliveryState.model_validate_json(state.model_dump_json())
            self._deliveries[pull_request, target] = _Row(revision, state)

    def mark_failed(self, pull_request: int, target: Target, error: str, wait_seconds: int) -> None:
        row = self._deliveries[pull_request, target]
        not_before = self._clock.at + timedelta(seconds=wait_seconds)
        self._deliveries[pull_request, target] = replace(
            row, failures=row.failures + 1, not_before=not_before
        )

    def fingerprint(self) -> object:
        """Something that differs whenever anything in here does."""
        rows = {key: (row.revision, row.failures) for key, row in self._deliveries.items()}
        return self._last_event, rows

    @contextmanager
    def desk_lock(self) -> Iterator[Any]:
        if self._is_locked:
            yield None
            return
        self._is_locked = True
        try:
            yield self
        finally:
            self._is_locked = False

    def check(self) -> None:
        """The lock of a registry in memory is never lost."""
