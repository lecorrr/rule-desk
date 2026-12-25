"""The loop around the engine: find clients with work, decide it, rest when there is none."""

from __future__ import annotations

import logging
import random
import threading
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass
from time import monotonic

import oracledb
from prometheus_client import Counter, Histogram

from ruledesk.adapters.oracle import broken_key, code_of, is_busy
from ruledesk.core.deciding import Decider
from ruledesk.engine.batch import Decided, decide
from ruledesk.engine.store import EngineStore, NoRulesError

log = logging.getLogger(__name__)

DECIDED = Counter("rule_engine_decisions_total", "Documents decided.", ["action"])
BATCH_SECONDS = Histogram("rule_engine_batch_seconds", "Time to decide one client's batch.")
FAILURES = Counter("rule_engine_failures_total", "Batches that failed and will be tried again.")

_CLIENTS_AT_ONCE = 200
_LONGEST_PAUSE_SECONDS = 30.0
_PATIENCE_SECONDS = 60.0
_LONG_LOCKED_SECONDS = 5.0
"""An engine has a client for less than a second. Then it is worth waiting for the lock."""
_NO_COINCIDENCE = 3
"""So many clients in a row cannot be decided: then it is not about the clients."""


@dataclass(frozen=True, slots=True)
class _Trouble:
    """A client whose batch fails. It rests longer and longer, and the others go on."""

    since: float
    rest_seconds: float
    until: float


class Engine:
    def __init__(self, store: EngineStore, batch: int = 200, idle_seconds: float = 0.5) -> None:
        self._store = store
        self._batch = batch
        self._idle_seconds = idle_seconds
        self._deciders: OrderedDict[str, Decider] = OrderedDict()
        self._in_force = ""
        self._last_success = monotonic()
        self._troubled: dict[str, _Trouble] = {}
        self._locked_since: dict[str, float] = {}
        self._waits_again_at = 0.0

    def problems(self) -> list[str]:
        """What is wrong, for the health check. The log names the clients."""
        now, found = monotonic(), []
        if (seconds := now - self._last_success) >= _PATIENCE_SECONDS:
            found.append(f"no success for {seconds:.0f} s")
        since = [trouble.since for trouble in list(self._troubled.values())]
        waited = [now - moment for moment in since + list(self._locked_since.values())]
        if stuck := [seconds for seconds in waited if seconds >= _PATIENCE_SECONDS]:
            found.append(
                f"clients that get no decisions: {len(stuck)}, the first for {max(stuck):.0f} s"
            )
        return found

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
        """One batch for each client that has work. Returns how many documents were decided. Raises
        when it is not about one client or two."""
        clients = self._store.clients_waiting(_CLIENTS_AT_ONCE + len(self._troubled))
        self._troubled = {who: self._troubled[who] for who in clients if who in self._troubled}
        self._locked_since = {
            who: self._locked_since[who] for who in clients if who in self._locked_since
        }
        if not clients:
            self._last_success = monotonic()
            return 0
        now = monotonic()
        clients = [
            who for who in clients if who not in self._troubled or self._troubled[who].until <= now
        ]
        if not clients:
            return 0
        # Engines that start together would otherwise ask for the same client again and again.
        start = random.randrange(len(clients))  # noqa: S311 - not a secret
        decided = failed_in_a_row = 0
        for client_code in clients[start:] + clients[:start]:
            if stop is not None and stop.is_set():
                break
            try:
                decided += self.decide_for(client_code)
            except NoRulesError:
                raise
            except Exception:
                self._let_rest(client_code)
                failed_in_a_row += 1
                if failed_in_a_row == _NO_COINCIDENCE:
                    raise
            else:
                self._troubled.pop(client_code, None)
                failed_in_a_row = 0
        return decided

    def _let_rest(self, client_code: str) -> None:
        now, before = monotonic(), self._troubled.get(client_code)
        rest_seconds = 1.0 if before is None else 2 * before.rest_seconds
        rest_seconds = min(rest_seconds, _LONGEST_PAUSE_SECONDS)
        since = now if before is None else before.since
        self._troubled[client_code] = _Trouble(since, rest_seconds, now + rest_seconds)
        FAILURES.inc()
        log.exception("client %s: failed, next try in %.0f s", client_code, rest_seconds)

    def decide_for(self, client_code: str) -> int:
        decisions: Sequence[Decided] = ()
        wait = self._waits_for(client_code)
        try:
            with (
                BATCH_SECONDS.time(),
                self._store.work(client_code, self._batch, wait=wait) as claim,
            ):
                if claim is None:
                    self._locked_since.setdefault(client_code, monotonic())
                else:
                    self._locked_since.pop(client_code, None)
                    outcome = decide(claim.work, self._decider(claim.work.digest))
                    claim.finish(outcome)
                    decisions = outcome.decisions
        except oracledb.Error as error:
            # The bank's own people can post a first payment to the same payee at the same moment.
            if not is_busy(error) and broken_key(error) != "KNOWN_PAYEES_PK":
                raise
            # Only the number: Oracle's text about a broken key shows the row, an account in it.
            log.info("client %s is busy, later: ORA-%05d", client_code, code_of(error))
            return 0
        self._last_success = monotonic()
        for one in decisions:
            DECIDED.labels(one.decision.action.value).inc()
        return len(decisions)

    def _waits_for(self, client_code: str) -> bool:
        """Whether this client was locked for so long that the engine should wait for it. Not for
        many of them one after the other, because meanwhile nobody else is served."""
        now = monotonic()
        is_long = now - self._locked_since.get(client_code, now) >= _LONG_LOCKED_SECONDS
        if not is_long or now < self._waits_again_at:
            return False
        self._waits_again_at = now + _LONG_LOCKED_SECONDS
        return True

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
