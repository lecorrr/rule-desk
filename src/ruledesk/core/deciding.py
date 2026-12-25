"""One decision: the first rule that matches a document.

The engine and every replay call `Decider.decide`. There is no second implementation.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from ruledesk.core.model import (
    DEFAULT_RULE_ID,
    KYIV,
    WEEKDAYS,
    Decision,
    Document,
    Facts,
    ListKind,
    RuleList,
    RuleSet,
    conditions_of,
)
from ruledesk.core.search import finder, searchable


@dataclass(frozen=True, slots=True)
class Posted:
    """What one client had posted automatically on one day so far."""

    total: int = 0
    count: int = 0

    def plus(self, amount: int) -> Posted:
        return Posted(self.total + amount, self.count + 1)


class Case:
    """A document with its facts, prepared once and then decided by any number of rule sets."""

    __slots__ = ("document", "facts", "local", "words")

    def __init__(self, document: Document, facts: Facts) -> None:
        self.document = document
        self.facts = facts
        self.local = document.submitted_at.astimezone(KYIV)
        self.words = searchable(document.purpose)

    @property
    def day(self) -> date:
        """The day in Kyiv to which the document belongs, whenever it gets decided."""
        return self.local.date()


# --- one test per condition

type Test = Callable[[Case, Posted], object]
type Lists = Mapping[str, RuleList]


def _client_in(name: str, lists: Lists) -> Test:
    entries = lists[name].entries
    return lambda case, _: case.document.client_code in entries


def _payee_in(name: str, lists: Lists) -> Test:
    entries = lists[name].entries
    if lists[name].kind is ListKind.IBAN:
        return lambda case, _: case.document.payee_iban in entries
    return lambda case, _: case.document.payee_tax_id in entries


def _payee_known(days: int) -> Test:
    age = timedelta(days=days)

    def test(case: Case, _: Posted) -> bool:
        since = case.facts.payee_paid_since
        return since is not None and case.document.submitted_at - since >= age

    return test


def _repeated(hours: int) -> Test:
    window = timedelta(hours=hours)

    def test(case: Case, _: Posted) -> bool:
        before = case.facts.same_payment_at
        return before is not None and case.document.submitted_at - before <= window

    return test


def _purpose_has(terms: frozenset[str]) -> Test:
    find = finder(terms)
    return lambda case, _: find(case.words)


def _not(test: Test) -> Test:
    return lambda case, posted: not test(case, posted)


TESTS: dict[str, Callable[[Any, Lists], Test]] = {
    "amount.over": lambda limit, _: lambda case, _p: case.document.amount > limit,
    "amount.at_most": lambda limit, _: lambda case, _p: case.document.amount <= limit,
    "client.in_list": _client_in,
    "client.not_in_list": lambda name, lists: _not(_client_in(name, lists)),
    "payee.in_list": _payee_in,
    "payee.not_in_list": lambda name, lists: _not(_payee_in(name, lists)),
    "payee.known_for_days": lambda days, _: _payee_known(days),
    "payee.newer_than_days": lambda days, _: _not(_payee_known(days)),
    "purpose.contains_any": lambda terms, _: _purpose_has(terms),
    "purpose.contains_none": lambda terms, _: _not(_purpose_has(terms)),
    "channel": lambda channels, _: lambda case, _p: case.document.channel in channels,
    "time.between": lambda hours, _: lambda case, _p: case.local.time() in hours,
    "time.outside": lambda hours, _: lambda case, _p: case.local.time() not in hours,
    "weekday": lambda days, _: lambda case, _p: WEEKDAYS[case.local.weekday()] in days,
    "today.total_over": lambda limit, _: (
        lambda case, posted: posted.total + case.document.amount > limit
    ),
    "today.total_at_most": lambda limit, _: (
        lambda case, posted: posted.total + case.document.amount <= limit
    ),
    "today.count_over": lambda limit, _: lambda _c, posted: posted.count + 1 > limit,
    "today.count_at_most": lambda limit, _: lambda _c, posted: posted.count + 1 <= limit,
    "repeated.within_hours": lambda hours, _: _repeated(hours),
}


class Decider:
    """A rule set made ready to decide many documents."""

    def __init__(self, rules: RuleSet) -> None:
        self._rules = [
            (
                Decision(rule.action, rule.id),
                tuple(
                    TESTS[name](value, rules.lists)
                    for name, value in conditions_of(rule.when).items()
                ),
            )
            for rule in rules.rules
        ]
        self._default = Decision(rules.default.action, DEFAULT_RULE_ID)

    def decide(self, case: Case, posted: Posted) -> Decision:
        for decision, tests in self._rules:
            for test in tests:
                if not test(case, posted):
                    break
            else:
                return decision
        return self._default
