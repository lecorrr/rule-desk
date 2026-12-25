"""The loop around the engine: find clients with work, decide it, rest when there is none."""

from __future__ import annotations

import logging
import random
import threading
from collections import OrderedDict
from collections.abc import Sequence
from time import monotonic

import oracledb
from prometheus_client import Counter, Histogram

from ruledesk.adapters.oracle import is_busy
from ruledesk.core.deciding import Decider
from ruledesk.engine.batch import Decided, decide
from ruledesk.engine.store import EngineStore

log = logging.getLogger(__name__)

DECIDED = Counter("rule_engine_decisions_total", "Documents decided.", ["action"])
BATCH_SECONDS = Histogram("rule_engine_batch_seconds", "Time to decide one client's batch.")
FAILURES = Counter("rule_engine_failures_total", "Batches that failed and will be tried again.")

_CLIENTS_AT_ONCE = 200
_LONGEST_PAUSE_SECONDS = 30.0
_PATIENCE_SECONDS = 60.0


class Engine:
    def __init__(self, store: EngineStore, batch: int = 200, idle_seconds: float = 0.5) -> None:
        self._store = store
        self._batch = batch
        self._idle_seconds = idle_seconds
        self._deciders: OrderedDict[str, Decider] = OrderedDict()
        self._in_force = ""
        self._last_success = monotonic()

    def problems(self) -> list[str]:
        """What is wrong, for the health check."""
        seconds = monotonic() - self._last_success
        if seconds < _PATIENCE_SECONDS:
            return []
        return [f"no success for {seconds:.0f} s"]

    def run(self, stop: threading.Event) -> None:
        """Until `stop` is set. After a failure it tries again, with longer and longer pauses."""
        pause = self._idle_seconds
        while not stop.is_set():
            try:
                decided = self.run_once(stop)
            except Exception:  # an engine that dies would leave every document waiting
                FAILURES.inc()
                log.exception("deciding failed, next try in %.1f s", pause)
                stop.wait(pause)
                pause = min(2 * pause, _LONGEST_PAUSE_SECONDS)
                continue
            pause = self._idle_seconds
            if not decided:
                stop.wait(self._idle_seconds)

    def run_once(self, stop: threading.Event | None = None) -> int:
        """One batch for each client that has work. Returns how many documents were decided."""
        clients = self._store.clients_waiting(_CLIENTS_AT_ONCE)
        if not clients:
            self._last_success = monotonic()
            return 0
        # Engines that start together would otherwise ask for the same client again and again.
        start = random.randrange(len(clients))  # noqa: S311 - not a secret
        decided = 0
        for client_code in clients[start:] + clients[:start]:
            if stop is not None and stop.is_set():
                break
            decided += self.decide_for(client_code)
        return decided

    def decide_for(self, client_code: str) -> int:
        decisions: Sequence[Decided] = ()
        try:
            with BATCH_SECONDS.time(), self._store.work(client_code, self._batch) as claim:
                if claim is not None:
                    outcome = decide(claim.work, self._decider(claim.work.digest))
                    claim.finish(outcome)
                    decisions = outcome.decisions
        except oracledb.Error as error:
            if not is_busy(error):
                raise
            log.info("client %s is busy, later: %s", client_code, error)
            return 0
        self._last_success = monotonic()
        for one in decisions:
            DECIDED.labels(one.decision.action.value).inc()
        return len(decisions)

    def _decider(self, digest: str) -> Decider:
        """A rule set never changes, so it is read once. Only the last few are kept."""
        if digest not in self._deciders:
            self._deciders[digest] = Decider(self._store.rules(digest))
            if len(self._deciders) > 4:
                self._deciders.popitem(last=False)
        if digest != self._in_force:
            self._in_force = digest
            log.info("rules %s are in force", digest[:12])
        return self._deciders[digest]
