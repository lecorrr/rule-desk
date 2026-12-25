"""The bank at work: clients send documents, and people finish those that the rules left to them."""

from __future__ import annotations

from collections import deque
from collections.abc import Sequence
from random import Random
from time import monotonic

from ruledesk.adapters.oracle import Database
from ruledesk.core.model import Document


class InternetBank:
    """One environment, with the rights that the bank's own program has there."""

    def __init__(self, database: Database) -> None:
        self._database = database
        self._people = Random("operators")  # noqa: S311 - nothing secret about it
        self._for_people: deque[tuple[float, int, int]] = deque()
        """When a batch was sent, its first id and its last one."""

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
