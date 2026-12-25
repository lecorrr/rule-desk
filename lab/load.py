"""How fast the engines decide, and whether they still decide right while they are killed.

`python -m lab.load` works in the CHECKS database, which belongs to the tests and holds nothing that
anybody needs, so it cannot run beside them. The engines are the real program, each in a process of
its own.
"""

from __future__ import annotations

import argparse
import os
import signal
import socket
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from itertools import batched, count
from pathlib import Path
from random import Random
from time import monotonic, sleep
from typing import Any

from lab.bank.live import InternetBank
from lab.bank.world import Traffic, clients
from ruledesk.adapters.environment import OracleEnvironment
from ruledesk.adapters.oracle import Database, Login
from ruledesk.core.change import Rollout
from ruledesk.core.deciding import Decider
from ruledesk.core.model import KYIV, RuleSet
from ruledesk.core.reading import read_rules
from ruledesk.core.replay import compare

ROOT = Path(__file__).parents[1]
_TABLES = (
    *("decisions", "client_days", "known_payees", "documents"),
    *("rule_switches", "rule_sets", "clients"),
)
_LONGEST_SECONDS = 600


class LoadError(Exception):
    """The engines did not do what they promise."""


@dataclass(frozen=True, slots=True)
class Logins:
    """The passwords of `.env`, for the CHECKS database."""

    values: dict[str, str]

    @classmethod
    def read(cls) -> Logins:
        lines = (ROOT / ".env").read_text().splitlines()
        return cls(dict(line.split("=", 1) for line in lines if "=" in line) | dict(os.environ))

    @property
    def dsn(self) -> str:
        return f"127.0.0.1:{self.values['ORACLE_PORT']}/CHECKS"

    def database(self, user: str, password: str) -> Database:
        return Database(Login(self.dsn, user, self.values[password], "BANK"), 4)


# --- the engines


@dataclass(slots=True)
class Engines:
    """So many processes of `rule-engine`."""

    logins: Logins
    how_many: int
    running: list[subprocess.Popen[bytes]] = field(default_factory=list)

    def __enter__(self) -> Engines:
        self.running = [self._start() for _ in range(self.how_many)]
        return self

    def __exit__(self, *_: object) -> None:
        for process in self.running:
            process.terminate()
        for process in self.running:
            process.wait(timeout=60)

    def _start(self) -> subprocess.Popen[bytes]:
        settings = {
            "RULE_ENGINE_DATABASE_DSN": self.logins.dsn,
            "RULE_ENGINE_DATABASE_PASSWORD": self.logins.values["ENGINE_PASSWORD"],
            "RULE_ENGINE_OPS_ADDRESS": f"127.0.0.1:{_free_port()}",
            "RULE_ENGINE_LOG_LEVEL": "ERROR",
        }
        program = Path(sys.executable).with_name("rule-engine")
        return subprocess.Popen(  # noqa: S603 - our own program
            [program],
            env=os.environ | settings,
        )

    def kill_one(self, dice: Random) -> None:
        """As a machine does that loses its power. Another one starts at once."""
        victim = dice.randrange(self.how_many)
        self.running[victim].send_signal(signal.SIGKILL)
        self.running[victim].wait()
        self.running[victim] = self._start()


def _free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


# --- one run


@dataclass(frozen=True, slots=True)
class Bench:
    logins: Logins
    admin: Database
    desk: OracleEnvironment
    bank: InternetBank
    rules: RuleSet
    other_rules: RuleSet
    """With a lower daily limit."""

    def prepare(self) -> None:
        with self.admin.transaction() as cursor:
            for table in _TABLES:
                cursor.execute(f"DELETE FROM {table}")  # noqa: S608 - names from this file
        self.desk.start(self.rules, "load")

    def send(self, how_many: int) -> None:
        today = datetime.now(UTC).astimezone(KYIV).date()
        everybody = clients(today)
        self.bank.open_accounts(everybody)
        # A Monday, whatever today is: on a Sunday hardly anybody pays.
        monday = today - timedelta(days=today.weekday())
        documents = Traffic(everybody).day(monday, how_many * 2)[:how_many]
        for some in batched(documents, 5_000, strict=False):
            self.bank.send(some)

    def waiting(self) -> int:
        with self.admin.transaction() as cursor:
            # As the engines ask, so that the index answers.
            cursor.execute(
                """
                SELECT COUNT(*) FROM documents
                WHERE CASE status WHEN 'waiting' THEN client_code END IS NOT NULL
                """
            )
            return int(cursor.fetchone()[0])

    def wait(self) -> None:
        deadline = monotonic() + _LONGEST_SECONDS
        while self.waiting():
            if monotonic() > deadline:
                raise LoadError(f"{self.waiting()} documents still wait")
            sleep(0.05)

    def verify(self, how_many: int) -> None:
        """Every document has one decision, numbered without a gap within its client, and it is the
        one that the rules of its switch give to the facts of that moment, limits included."""
        today = self.desk.now().astimezone(KYIV).date()
        rules = {one.switch: Decider(self.desk.rules(one.digest)) for one in self.desk.switches()}
        history = self.desk.history(today - timedelta(days=1), today)
        found = compare(history, rules, rules[1])
        if (found.documents.count, found.unproven) != (how_many, 0):
            raise LoadError(
                f"{found.documents.count} decisions for {how_many} documents, "
                f"{found.unproven} of them not by the rules"
            )
        with self.admin.transaction() as cursor:
            cursor.execute(
                """
                SELECT COUNT(*)
                FROM clients c
                JOIN (
                    SELECT client_code, COUNT(*) AS decisions, MAX(client_no) AS latest
                    FROM decisions
                    GROUP BY client_code
                ) d ON d.client_code = c.code
                WHERE c.decided <> d.decisions OR c.decided <> d.latest
                """
            )
            if cursor.fetchone()[0]:
                raise LoadError("a client has other decisions than were counted")


def speed(bench: Bench, engines: int, documents: int) -> float:
    """Documents per second. Nothing else happens, and all of them wait from the beginning."""
    bench.prepare()
    bench.send(documents)
    with Engines(bench.logins, engines):
        while bench.waiting() == documents:
            sleep(0.02)
        began, left = monotonic(), bench.waiting()
        bench.wait()
        took = monotonic() - began
    bench.verify(documents)
    return left / took


@dataclass(slots=True)
class Trouble:
    kills: int = 0
    switches: int = 0
    longest_switch: float = 0.0


def trouble(bench: Bench, engines: int, documents: int) -> Trouble:
    """An engine is killed every half second, and the rules change every second."""
    bench.prepare()
    bench.send(documents)
    done, seen, dice = threading.Event(), Trouble(), Random(1)  # noqa: S311 - nothing secret
    with Engines(bench.logins, engines) as running, _switching(bench, done, seen):
        while bench.waiting():
            sleep(0.5)
            running.kill_one(dice)
            seen.kills += 1
        done.set()
    bench.verify(documents)
    return seen


@contextmanager
def _switching(bench: Bench, done: threading.Event, seen: Trouble) -> Iterator[None]:
    """A release goes out and comes back, over and over."""

    def timed(switch: Callable[..., Rollout], *how: Any) -> None:
        began = monotonic()
        switch(*how, "load")
        seen.switches += 1
        seen.longest_switch = max(seen.longest_switch, monotonic() - began)

    def work() -> None:
        for release in count(1):
            if done.wait(1):
                return
            timed(bench.desk.roll_out, release, bench.other_rules, bench.rules.digest)
            done.wait(1)
            timed(bench.desk.roll_back, release, bench.rules, bench.other_rules.digest)

    with ThreadPoolExecutor(1) as pool:
        switching = pool.submit(work)
        try:
            yield
        finally:
            done.set()
        switching.result()


def say(text: str) -> None:
    print(text, flush=True)  # noqa: T201 - this is what it is for


def main(arguments: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m lab.load", description=__doc__)
    parser.add_argument("--documents", type=int, default=20_000)
    parser.add_argument("--engines", type=int, nargs="+", default=[1, 2, 4, 8])
    chosen = parser.parse_args(arguments)
    logins = Logins.read()
    folder = ROOT / "lab" / "rules"
    files = {str(p.relative_to(folder)): p.read_text() for p in folder.rglob("*.yaml")}
    lower = {path: text.replace("1 500 000.00", "300 000.00") for path, text in files.items()}
    with (
        closing(logins.database("system", "ORACLE_PASSWORD")) as admin,
        closing(logins.database("desk", "DESK_PASSWORD")) as desk,
        closing(logins.database("bank_app", "BANK_APP_PASSWORD")) as bank,
    ):
        bench = Bench(
            logins=logins,
            admin=admin,
            desk=OracleEnvironment(desk),
            bank=InternetBank(bank),
            rules=read_rules(files),
            other_rules=read_rules(lower),
        )
        for engines in chosen.engines:
            rate = speed(bench, engines, chosen.documents)
            say(f"{engines} engines: {rate:,.0f} documents per second, every decision proven")
        seen = trouble(bench, max(chosen.engines), 3 * chosen.documents)
        say(
            f"{seen.kills} engines killed and the rules switched {seen.switches} times meanwhile: "
            f"every document decided once and by the rules of its moment. "
            f"The longest switch took {seen.longest_switch:.1f} s"
        )
        bench.prepare()
    return 0


if __name__ == "__main__":
    sys.exit(main())
