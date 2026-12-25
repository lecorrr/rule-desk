"""The desk as a running program: three loops, and the lock that makes it the only one."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from ruledesk.desk.checking import Checker
from ruledesk.desk.deploying import Deployer
from ruledesk.desk.loops import Loop
from ruledesk.desk.notifying import Notifier
from ruledesk.desk.records import Records
from ruledesk.desk.reviewing import Reviewer
from ruledesk.ports import Environment, Products, Registry

_NOTIFY_SECONDS = 10.0
"""How soon a product that was unavailable is asked again."""
_LONGEST_STEP_SECONDS = 60.0


@dataclass(frozen=True, slots=True)
class Bank:
    """The two environments. A check replays a month, so it gets a way of its own into production:
    one that is busy must not hold up a watch."""

    test: Environment
    production: Environment
    production_for_checks: Environment


class Desk:
    def __init__(
        self,
        products: Products,
        registry: Registry,
        bank: Bank,
        poll_seconds: float = 60.0,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        records = Records(registry, products.addresses, self.wake, now)
        checker = Checker(products.code, registry, bank.production_for_checks)
        self.reviewer = Reviewer(products, registry, bank.production, checker, records)
        self.deployer = Deployer(products.code, registry, bank.test, bank.production, records)
        self.notifier = Notifier(products, registry, bank.production)
        self._registry = registry
        self._loops = [
            Loop("review", self.reviewer.run_once, poll_seconds),
            Loop("deploy", self.deployer.run_once, poll_seconds),
            Loop("notify", self.notifier.run_once, min(poll_seconds, _NOTIFY_SECONDS)),
        ]
        self._patience_seconds = 5 * poll_seconds + _LONGEST_STEP_SECONDS
        self._is_active = False

    def wake(self) -> None:
        for loop in self._loops:
            loop.wake()
