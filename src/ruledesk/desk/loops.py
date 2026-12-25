"""What the loops of the desk have in common.

A loop runs when it is woken, and every minute or so without that, because whoever should have woken
it may have failed to. A run that has found something urgent asks for the next one sooner.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterable
from time import monotonic

from prometheus_client import Counter, Histogram

from ruledesk.ports import StaleChangeError, UnavailableError

log = logging.getLogger(__name__)

RUN_SECONDS = Histogram("rule_desk_loop_seconds", "Time of one run of a loop.", ["loop"])
FAILURES = Counter("rule_desk_failures_total", "What failed and will be tried again.", ["loop"])

_RETRY_SECONDS = 5.0
_PAUSE_SECONDS = 1.0
"""Webhooks come in bursts. The products get at least this pause between two runs."""
_PAUSE_PER_RUN = 9
"""Urgent runs take a tenth of the time at most. The databases they read have other work."""


class Round:
    """Follows one pull request after another, again in each run. One that fails does not hold up
    the rest, and one that keeps failing is a problem for the health check."""

    def __init__(self, follow: Callable[[int], None]) -> None:
        self._follow = follow
        self._failing_since: dict[int, float] = {}

    def run(self, numbers: Iterable[int]) -> None:
        failed = [number for number in numbers if not self._succeeds(number)]
        now = monotonic()
        self._failing_since = {number: self._failing_since.get(number, now) for number in failed}

    def _succeeds(self, number: int) -> bool:
        try:
            self._follow(number)
        except StaleChangeError as error:
            log.info("%s, the next run reads it again", error)
        except UnavailableError as error:
            # Another one may get through: a product can fail over one of them and no other.
            FAILURES.labels(threading.current_thread().name).inc()
            log.warning("pull request %d has to wait: %s", number, error)
            return False
        except Exception:
            FAILURES.labels(threading.current_thread().name).inc()
            log.exception("pull request %d: failed, will be tried again", number)
            return False
        return True

    def problems(self, patience_seconds: float) -> list[str]:
        """The pull requests that have failed in every run for longer than this."""
        waited = {number: monotonic() - since for number, since in self._failing_since.items()}
        return [
            f"pull request {number} has failed for {seconds:.0f} s"
            for number, seconds in waited.items()
            if seconds > patience_seconds
        ]


class Loop:
    """`run_once` returns in how many seconds it has to run again, or None: nothing is urgent."""

    def __init__(
        self, name: str, run_once: Callable[[], float | None], poll_seconds: float
    ) -> None:
        self.name = name
        self._run_once = run_once
        self._poll_seconds = poll_seconds
        self._wake = threading.Event()
        self._last_success = monotonic()

    def wake(self) -> None:
        self._wake.set()

    def seconds_since_success(self) -> float:
        return monotonic() - self._last_success

    def run(self, stop: threading.Event) -> None:
        while not stop.is_set():
            self._wake.clear()  # before the run, so that whatever happens during it counts
            self._wake.wait(self._attempt())
            stop.wait(_PAUSE_SECONDS)

    def _attempt(self) -> float:
        """Returns how long to wait for the next run, if nobody wakes the loop before that."""
        began = monotonic()
        try:
            with RUN_SECONDS.labels(self.name).time():
                urgent_seconds = self._run_once()
        except UnavailableError as error:
            log.warning("%s: %s", self.name, error)
        except Exception:
            log.exception("%s failed", self.name)
        else:
            self._last_success = monotonic()
            if urgent_seconds is None:
                return self._poll_seconds
            return max(urgent_seconds, _PAUSE_PER_RUN * (self._last_success - began))
        FAILURES.labels(self.name).inc()
        return _RETRY_SECONDS
