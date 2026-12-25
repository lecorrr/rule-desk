"""The bank at work: clients send documents, and people finish those that the rules left to them."""

from __future__ import annotations

import logging
import threading
from collections import Counter, deque
from collections.abc import Sequence
from datetime import UTC, datetime
from random import Random
from time import monotonic

import oracledb

from lab.bank.world import Client, Traffic
from ruledesk.adapters.oracle import Database
from ruledesk.core.model import Document

log = logging.getLogger(__name__)

_PERSON_TAKES_SECONDS = 20.0


class InternetBank:
    """One environment, with the rights that the bank's own program has there."""

    def __init__(self, database: Database) -> None:
        self._database = database
        self._people = Random("operators")  # noqa: S311 - nothing secret about it
        self._for_people: deque[tuple[float, int, int]] = deque()
        """When a batch was sent, its first id and its last one."""

    def open_accounts(self, clients: Sequence[Client]) -> None:
        with self._database.transaction() as cursor:
            cursor.execute("SELECT code FROM clients")
            there = {code for (code,) in cursor}
            missing = [(one.code, one.name) for one in clients if one.code not in there]
            if missing:
                cursor.executemany("INSERT INTO clients (code, name) VALUES (:1, :2)", missing)

    def send(self, documents: Sequence[Document]) -> list[int]:
        """They are submitted now, by the clock of the database. Returns their ids."""
        with self._database.transaction() as cursor:
            ids = cursor.var(int, arraysize=len(documents))
            cursor.setinputsizes(*[None] * 6, ids)
            cursor.executemany(
                """
                INSERT INTO documents
                    (client_code, payee_iban, payee_tax_id, amount, purpose, channel)
                VALUES (:1, :2, :3, :4, :5, :6)
                RETURNING id INTO :7
                """,
                [
                    (
                        one.client_code,
                        one.payee_iban,
                        one.payee_tax_id,
                        one.amount,
                        one.purpose,
                        one.channel,
                    )
                    for one in documents
                ],
            )
            sent = [ids.getvalue(row)[0] for row in range(len(documents))]
        self._for_people.append((monotonic(), min(sent), max(sent)))
        return sent

    def statuses(self, ids: Sequence[int]) -> Counter[str]:
        """What became of these documents. They were sent by one program, so their numbers lie
        close together."""
        wanted = set(ids)
        with self._database.transaction() as cursor:
            cursor.execute(
                "SELECT id, status FROM documents WHERE id BETWEEN :first AND :last",
                first=min(ids),
                last=max(ids),
            )
            return Counter(status for number, status in cursor if number in wanted)

    def finish(self) -> int:
        """People look at what is theirs, some time after it was sent."""
        finished = 0
        while self._for_people and monotonic() - self._for_people[0][0] > _PERSON_TAKES_SECONDS:
            _, first, last = self._for_people.popleft()
            with self._database.transaction() as cursor:
                cursor.execute(
                    """
                    SELECT id FROM documents
                    WHERE id BETWEEN :first AND :last AND status = 'in_review'
                    """,
                    first=first,
                    last=last,
                )
                for number in [number for (number,) in cursor]:
                    status = "posted" if self._people.random() < 0.94 else "rejected"
                    cursor.callproc("back_office.finish", [number, status])
                    finished += 1
        return finished


def work(
    banks: Sequence[InternetBank], traffic: Traffic, per_minute: float, stop: threading.Event
) -> None:
    """The same documents go to every environment, until `stop` is set."""
    due = 0.0
    while not stop.wait(1.0):
        due += per_minute / 60
        documents: list[Document] = []
        while len(documents) < int(due):
            documents += traffic.payment(datetime.now(UTC))
        due -= len(documents)
        try:
            for bank in banks:
                if documents:
                    bank.send(documents)
                bank.finish()
        except oracledb.Error as error:
            log.warning("the bank stands still, next try in 5 s: %s", error)
            stop.wait(5.0)
