"""The past, decided again.

`compare` walks through documents the bank has already decided and does two things with each. It
decides the document with the rules of that time and expects the decision the engine came to: that
proves the replay. And it decides the document with the rules before and after a change: that is the
forecast.

A watch after a rollout is the same walk over what came in since, with what really happened in the
place of "after".
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from itertools import groupby

from pydantic import BaseModel, ConfigDict

from ruledesk.core.deciding import Case, Decider, Posted
from ruledesk.core.model import Action, Decision

EXAMPLES = 10
_HOUR = timedelta(hours=1)
_STRICTNESS = {action: level for level, action in enumerate(Action)}


@dataclass(frozen=True, slots=True)
class PastDecision:
    """A document with the decision the bank came to."""

    case: Case
    decision: Decision
    switch: int
    """Which switch of rules was in force. The same rules can come into force twice."""


class _Stored(BaseModel):
    """Results are kept in the registry as JSON and read back."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class Tally(_Stored):
    count: int = 0
    amount: int = 0

    def __add__(self, other: Tally) -> Tally:
        return Tally(count=self.count + other.count, amount=self.amount + other.amount)


class Hour(_Stored):
    """What a change does to the documents submitted in one hour."""

    start: datetime
    loosened: Tally = Tally()
    """Decided less strictly than before, such as posted where a person used to look."""
    tightened: Tally = Tally()


class Shift(_Stored):
    """Documents that one rule used to decide and another rule decides now, with another result."""

    before: Decision
    after: Decision
    tally: Tally


class Example(_Stored):
    document_id: int
    payee: str
    amount: int
    before: Decision
    after: Decision


class Comparison(_Stored):
    documents: Tally = Tally()
    posted_before: Tally = Tally()
    posted_after: Tally = Tally()
    unproven: int = 0
    """Decisions that the replay did not come to again. Anything but 0 makes the rest worthless."""
    unproven_examples: tuple[Example, ...] = ()
    """Here `before` is what the bank decided and `after` is what the replay makes of it."""
    shifts: tuple[Shift, ...] = ()
    hours: tuple[Hour, ...] = ()
    """Only hours in which something changes, in order."""
    examples: tuple[Example, ...] = ()
    """The largest documents that are decided differently."""

    @property
    def loosened(self) -> Mapping[datetime, Tally]:
        return {hour.start: hour.loosened for hour in self.hours}

    @property
    def tightened(self) -> Mapping[datetime, Tally]:
        return {hour.start: hour.tightened for hour in self.hours}

    @property
    def changed(self) -> Tally:
        return sum((shift.tally for shift in self.shifts), Tally())

    @property
    def newly_posted(self) -> Tally:
        """Money that no person looks at any more."""
        return sum((s.tally for s in self.shifts if s.after.action is Action.POST), Tally())


def masked(iban: str) -> str:
    """Enough of an IBAN to recognise it, too little to use it."""
    return f"{iban[:2]}…{iban[-4:]}"


@dataclass(slots=True)
class _Sum:
    """A tally under construction."""

    count: int = 0
    amount: int = 0

    def add(self, amount: int) -> None:
        self.count += 1
        self.amount += amount

    def tally(self) -> Tally:
        return Tally(count=self.count, amount=self.amount)


@dataclass(slots=True)
class _Sums:
    documents: _Sum = field(default_factory=_Sum)
    posted_before: _Sum = field(default_factory=_Sum)
    posted_after: _Sum = field(default_factory=_Sum)
    unproven: int = 0
    unproven_examples: list[Example] = field(default_factory=list)
    shifts: defaultdict[tuple[Decision, Decision], _Sum] = field(
        default_factory=lambda: defaultdict(_Sum)
    )
    loosened: defaultdict[datetime, _Sum] = field(default_factory=lambda: defaultdict(_Sum))
    tightened: defaultdict[datetime, _Sum] = field(default_factory=lambda: defaultdict(_Sum))
    examples: list[Example] = field(default_factory=list)

    def count(self, case: Case, before: Decision, after: Decision) -> None:
        amount = case.document.amount
        self.documents.add(amount)
        if before.action is Action.POST:
            self.posted_before.add(amount)
        if after.action is Action.POST:
            self.posted_after.add(amount)
        if before.action is after.action:
            return
        self.shifts[before, after].add(amount)
        looser = _STRICTNESS[after.action] < _STRICTNESS[before.action]
        hour = case.document.submitted_at.replace(minute=0, second=0, microsecond=0)
        (self.loosened if looser else self.tightened)[hour].add(amount)
        self._remember(self.examples, _example(case, before, after))

    def add_unproven(self, case: Case, decided: Decision, again: Decision) -> None:
        self.unproven += 1
        self._remember(self.unproven_examples, _example(case, decided, again))

    @staticmethod
    def _remember(examples: list[Example], example: Example) -> None:
        examples.append(example)
        if len(examples) > 50 * EXAMPLES:
            examples[:] = _largest(examples)

    def comparison(self) -> Comparison:
        hours = sorted(self.loosened.keys() | self.tightened.keys())
        return Comparison(
            documents=self.documents.tally(),
            posted_before=self.posted_before.tally(),
            posted_after=self.posted_after.tally(),
            unproven=self.unproven,
            unproven_examples=_largest(self.unproven_examples),
            shifts=_ordered(
                Shift(before=before, after=after, tally=total.tally())
                for (before, after), total in self.shifts.items()
            ),
            hours=tuple(
                Hour(
                    start=at,
                    loosened=self.loosened[at].tally(),
                    tightened=self.tightened[at].tally(),
                )
                for at in hours
            ),
            examples=_largest(self.examples),
        )


def _example(case: Case, before: Decision, after: Decision) -> Example:
    document = case.document
    return Example(
        document_id=document.id,
        payee=masked(document.payee_iban),
        amount=document.amount,
        before=before,
        after=after,
    )


def _largest(examples: Iterable[Example]) -> tuple[Example, ...]:
    return tuple(sorted(examples, key=lambda e: (-e.amount, e.document_id))[:EXAMPLES])


def _ordered(shifts: Iterable[Shift]) -> tuple[Shift, ...]:
    return tuple(sorted(shifts, key=lambda s: (-s.tally.count, s.before.rule_id, s.after.rule_id)))


def compare(
    history: Iterable[PastDecision],
    rules_then: Mapping[int, Decider],
    before: Decider,
    after: Decider | None = None,
    only_switch: int | None = None,
) -> Comparison:
    """Compare the rules `before` with the rules `after`, or with what was really decided.

    `history` holds whole days, client by client, each client's documents in the order in which they
    were decided. With `only_switch`, documents decided under other switches still fill the day's
    totals but are not counted.
    """
    sums = _Sums()
    nothing = Posted()
    for _, decisions in groupby(history, key=lambda past: past.case.document.client_code):
        # What the client had posted on each day: in reality, with the old rules, with the new ones.
        real_days: dict[date, Posted] = {}
        old_days: dict[date, Posted] = {}
        new_days: dict[date, Posted] = {}
        for past in decisions:
            case, day, amount = past.case, past.case.day, past.case.document.amount
            posted = real_days.get(day, nothing)
            again = rules_then[past.switch].decide(case, posted)
            if past.decision.action is Action.POST:
                real_days[day] = posted.plus(amount)

            posted = old_days.get(day, nothing)
            old = before.decide(case, posted)
            if old.action is Action.POST:
                old_days[day] = posted.plus(amount)

            new = past.decision
            if after is not None:
                posted = new_days.get(day, nothing)
                new = after.decide(case, posted)
                if new.action is Action.POST:
                    new_days[day] = posted.plus(amount)

            if only_switch is None or past.switch == only_switch:
                if again != past.decision:
                    sums.add_unproven(case, past.decision, again)
                sums.count(case, old, new)
    return sums.comparison()


def combined(parts: Iterable[Comparison]) -> Comparison:
    """One comparison out of several, each made over other clients."""
    parts = list(parts)
    shifts: defaultdict[tuple[Decision, Decision], Tally] = defaultdict(Tally)
    hours: dict[datetime, Hour] = {}
    for part in parts:
        for shift in part.shifts:
            shifts[shift.before, shift.after] += shift.tally
        for hour in part.hours:
            so_far = hours.get(hour.start, Hour(start=hour.start))
            hours[hour.start] = Hour(
                start=hour.start,
                loosened=so_far.loosened + hour.loosened,
                tightened=so_far.tightened + hour.tightened,
            )
    return Comparison(
        documents=sum((part.documents for part in parts), Tally()),
        posted_before=sum((part.posted_before for part in parts), Tally()),
        posted_after=sum((part.posted_after for part in parts), Tally()),
        unproven=sum(part.unproven for part in parts),
        unproven_examples=_largest(e for part in parts for e in part.unproven_examples),
        shifts=_ordered(Shift(before=b, after=a, tally=tally) for (b, a), tally in shifts.items()),
        hours=tuple(hours[start] for start in sorted(hours)),
        examples=_largest(e for part in parts for e in part.examples),
    )


def worst_stretch(by_hour: Mapping[datetime, Tally], hours: int) -> Tally:
    """The most that `hours` hours in a row ever held, the count and the amount each on its own."""
    if not by_hour:
        return Tally()
    most_count = most_amount = count = amount = 0
    at, last = min(by_hour), max(by_hour)
    while at <= last:
        coming = by_hour.get(at, Tally())
        leaving = by_hour.get(at - hours * _HOUR, Tally())
        count += coming.count - leaving.count
        amount += coming.amount - leaving.amount
        most_count, most_amount = max(most_count, count), max(most_amount, amount)
        at += _HOUR
    return Tally(count=most_count, amount=most_amount)
