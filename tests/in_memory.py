"""The bank and the registry without Oracle, for tests that try thousands of ways through the desk.

`tests/contract` runs the same tests against these and against the real ones.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta

from samples import NOON

from ruledesk.core.change import Rollout
from ruledesk.core.deciding import Case, Decider, Posted
from ruledesk.core.flow import InForce
from ruledesk.core.model import Action, Document, Facts, RuleSet
from ruledesk.core.replay import Comparison, PastDecision, compare
from ruledesk.engine.batch import Waiting, Work, decide
from ruledesk.ports import Replay, Span, SwitchRejectedError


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
