"""The desk as a running program: three loops, and the lock that makes it the only one."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from prometheus_client import Gauge

from ruledesk.desk.checking import Checker
from ruledesk.desk.deploying import Deployer
from ruledesk.desk.loops import Loop
from ruledesk.desk.notifying import Notifier
from ruledesk.desk.records import Records
from ruledesk.desk.reviewing import Reviewer
from ruledesk.ports import DeskLock, Environment, Products, Registry

log = logging.getLogger(__name__)

ACTIVE = Gauge("rule_desk_active", "1: this desk works. 0: it stands by, another one works.")

_NOTIFY_SECONDS = 10.0
"""How soon a product that was unavailable is asked again."""
_STANDBY_SECONDS = 5.0
_LOCK_CHECK_SECONDS = 5.0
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

    def problems(self) -> list[str]:
        """What is wrong, for the health check. A desk that stands by is well."""
        if not self._is_active:
            return []
        found = [
            f"{loop.name} has had no success for {loop.seconds_since_success():.0f} s"
            for loop in self._loops
            if loop.seconds_since_success() > self._patience_seconds
        ]
        for one in (self.reviewer.round, self.deployer.round):
            found += one.problems(self._patience_seconds)
        return [*found, self.deployer.drift] if self.deployer.drift else found

    def run(self, stop: threading.Event) -> None:
        """Until `stop` is set. Raises when it may not go on, and the supervisor starts it again."""
        is_logged = False
        while not stop.is_set():
            with self._registry.desk_lock() as lock:
                if lock is not None:
                    self._run_loops(lock, stop)
                    return
            if not is_logged:
                log.info("another desk is at work, this one stands by")
                is_logged = True
            stop.wait(_STANDBY_SECONDS)

    def _run_loops(self, lock: DeskLock, stop: threading.Event) -> None:
        threads = [
            threading.Thread(target=loop.run, args=(stop,), name=loop.name, daemon=True)
            for loop in self._loops
        ]
        log.info("this desk is at work")
        self._is_active = True
        ACTIVE.set(1)
        for thread in threads:
            thread.start()
        try:
            while not stop.wait(_LOCK_CHECK_SECONDS):
                lock.check()
                if dead := [thread.name for thread in threads if not thread.is_alive()]:
                    raise RuntimeError(f"{', '.join(dead)} stopped working")
        finally:
            stop.set()
            self.wake()
            for thread in threads:  # a step that has begun may finish
                thread.join(_LONGEST_STEP_SECONDS)
            ACTIVE.set(0)
            self._is_active = False
