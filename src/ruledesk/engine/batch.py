"""Deciding the waiting documents of one client, without the database."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime

from ruledesk.core.deciding import Case, Decider, Posted
from ruledesk.core.model import Action, Decision, Document, Facts


@dataclass(frozen=True, slots=True)
class Waiting:
    """A document without a decision, with what the database knows about it."""

    document: Document
    facts: Facts


@dataclass(frozen=True, slots=True)
class Work:
    """The next documents of a client that nobody else can touch now."""

    client_code: str
    decided: int
    """How many decisions the client has already."""
    switch: int
    """The rules in force, which cannot change before this work is finished."""
    digest: str
    now: datetime
    waiting: Sequence[Waiting]
    posted: Mapping[date, Posted]


@dataclass(frozen=True, slots=True)
class Decided:
    document_id: int
    client_no: int
    day: date
    decision: Decision
    facts: Facts


@dataclass(frozen=True, slots=True)
class Outcome:
    decisions: list[Decided] = field(default_factory=list)
    posted: dict[date, Posted] = field(default_factory=dict)
    """The new totals of the days on which something was posted."""
    new_payees: list[str] = field(default_factory=list)


def decide(work: Work, decider: Decider) -> Outcome:
    """Each document sees what the ones before it did: the day's totals and the payees paid."""
    outcome = Outcome()
    paid_now: set[str] = set()
    for number, waiting in enumerate(work.waiting, start=work.decided + 1):
        document, facts = waiting.document, waiting.facts
        if facts.payee_paid_since is None and document.payee_iban in paid_now:
            facts = Facts(payee_paid_since=work.now, same_payment_at=facts.same_payment_at)
        case = Case(document, facts)
        posted = outcome.posted.get(case.day) or work.posted.get(case.day) or Posted()
        decision = decider.decide(case, posted)
        if decision.action is Action.POST:
            outcome.posted[case.day] = posted.plus(document.amount)
            if facts.payee_paid_since is None:
                paid_now.add(document.payee_iban)
                outcome.new_payees.append(document.payee_iban)
        outcome.decisions.append(Decided(document.id, number, case.day, decision, facts))
    return outcome
