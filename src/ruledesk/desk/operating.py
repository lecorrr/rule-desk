"""What a person does by hand, past the running desk: each function is a command."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from ruledesk.core.change import Change, Rollout
from ruledesk.core.flow import InForce
from ruledesk.core.inspecting import inspect
from ruledesk.core.model import RuleSet
from ruledesk.core.reading import UnreadableError
from ruledesk.core.releasing import aborted_by_hand
from ruledesk.desk.records import Records
from ruledesk.errors import RuleDeskError
from ruledesk.ports import Addresses, CodeHost, Registry, RuleStore


class CommandError(RuleDeskError):
    """The command makes no sense now. Says why."""


def abort(
    registry: Registry,
    addresses: Addresses,
    pull_request: int,
    why: str,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> Change:
    """Ends a change between its merge and production. The desk may work at the same time."""
    change = registry.change(pull_request)
    if change is None:
        raise CommandError(f"пул-реквесту №{pull_request} у журналі немає")
    records = Records(registry, addresses, on_change=lambda: None, now=now)
    return records.move(change, aborted_by_hand(change, why))


def release_to_roll_back(production: RuleStore) -> InForce:
    """The release that is in force, if there is one."""
    in_force = production.in_force()
    if in_force is None:
        raise CommandError("у проді ще немає жодних правил")
    if in_force.rolled_back is not None:
        raise CommandError(f"реліз {in_force.rolled_back} уже повернуто: {in_force.reason}")
    if in_force.release is None:
        raise CommandError("у проді діють перші правила, повертати нема до чого")
    return in_force


def roll_back(production: RuleStore, in_force: InForce, why: str) -> Rollout:
    """Puts the rules from before the release in force again. This needs the bank's database and
    nothing else: the desk, its registry and the products may all be down."""
    if in_force.release is None or in_force.previous is None:
        raise ValueError("only a release can be rolled back")
    before = production.rules(in_force.previous)
    return production.roll_back(in_force.release, before, in_force.digest, why)


def require_rules(test: RuleStore, production: RuleStore) -> None:
    """A desk has nothing to compare with where nobody has put any rules in force."""
    for name, environment in (("на тесті", test), ("у проді", production)):
        if environment.in_force() is None:
            raise CommandError(f"{name} ще немає правил, їх вводить `rule-desk bootstrap`")


def bootstrap(code: CodeHost, test: RuleStore, production: RuleStore) -> None:
    """Puts first rules in force where there are none: those of the main branch, or on test those
    that production has. Rules that are there stay, because only a pull request changes them."""
    in_force = production.in_force()
    if in_force is not None and test.in_force() is not None:
        return
    rules = _on_main(code) if in_force is None else production.rules(in_force.digest)
    for environment in (test, production):
        if environment.in_force() is None:
            environment.start(rules, "перші правила")


def _on_main(code: CodeHost) -> RuleSet:
    files = code.files(code.main())
    found = inspect(files, files)
    if found.rules is None or found.problems:
        raise UnreadableError(list(found.problems))
    return found.rules
