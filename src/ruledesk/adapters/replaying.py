"""Replays of an environment, shared out among processes. Deciding is plain Python, and one process
would need minutes for the month of a larger bank.
"""

from __future__ import annotations

from concurrent.futures import Future, ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from functools import cache

from ruledesk.adapters.environment import OracleEnvironment
from ruledesk.adapters.oracle import Database, Login
from ruledesk.core.deciding import Decider
from ruledesk.core.replay import Comparison, combined, compare
from ruledesk.ports import Replay

# The database sorts a month before it gives the first row.
_LONGEST_QUERY_SECONDS = 600


class ReplayingEnvironment(OracleEnvironment):
    def __init__(self, login: Login, processes: int) -> None:
        self._own_database = Database(login, connections=4)
        super().__init__(self._own_database)
        self._login = login
        self._processes = processes
        self._pool: ProcessPoolExecutor | None = None

    def close(self) -> None:
        if self._pool is not None:
            self._pool.shutdown(cancel_futures=True)
        self._own_database.close()

    def replay(self, what: Replay) -> Comparison:
        if self._pool is None:
            self._pool = ProcessPoolExecutor(self._processes)
        jobs: list[Future[Comparison]] = []
        try:
            jobs.extend(
                self._pool.submit(_replay_part, self._login, what, part, self._processes)
                for part in range(self._processes)
            )
            return combined(job.result() for job in jobs)
        except BrokenProcessPool:
            self._pool = None  # somebody killed a process, the next replay gets new ones
            raise
        finally:
            for job in jobs:
                job.cancel()


# --- in the other processes


@cache
def _database(login: Login) -> Database:
    """Two connections: old rules are read while the history is still coming through the other."""
    return Database(login, connections=2, timeout_seconds=_LONGEST_QUERY_SECONDS)


class _RulesThen(dict[int, Decider]):
    """The rules that were in force under each switch, read when the first document needs them."""

    def __init__(self, environment: OracleEnvironment) -> None:
        super().__init__()
        self._environment = environment
        self._digests = {one.switch: one.digest for one in environment.switches()}
        self._deciders: dict[str, Decider] = {}

    def __missing__(self, switch: int) -> Decider:
        digest = self._digests[switch]
        if digest not in self._deciders:
            self._deciders[digest] = Decider(self._environment.rules(digest))
        self[switch] = self._deciders[digest]
        return self[switch]


def _replay_part(login: Login, what: Replay, part: int, parts: int) -> Comparison:
    environment = OracleEnvironment(_database(login))
    return compare(
        environment.history(what.first, what.last, part, parts),
        _RulesThen(environment),
        Decider(what.before),
        Decider(what.after) if what.after else None,
        what.only_switch,
    )
