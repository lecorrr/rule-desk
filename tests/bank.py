"""A bank database for tests: empty at the start, with a few ways to put something in."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from samples import document

from ruledesk.adapters.environment import OracleEnvironment
from ruledesk.adapters.oracle import Database
from ruledesk.core.model import Document, RuleSet
from ruledesk.engine.loop import Engine
from ruledesk.engine.store import EngineStore

_TABLES = (
    "decisions",
    "client_days",
    "known_payees",
    "documents",
    "rule_switches",
    "rule_sets",
    "clients",
)


@dataclass(frozen=True, slots=True)
class Bank:
    """The same database under the login of each user."""

    admin: Database
    engine_login: Database
    desk_login: Database
    app_login: Database

    def clear(self) -> None:
        with self.admin.transaction() as cursor:
            for table in _TABLES:
                cursor.execute(f"DELETE FROM {table}")

    @property
    def environment(self) -> OracleEnvironment:
        return OracleEnvironment(self.desk_login)

    def engine(self, batch: int = 200) -> Engine:
        return Engine(EngineStore(self.engine_login), batch, idle_seconds=0.01)

    def start(self, rules: RuleSet) -> None:
        self.environment.start(rules, "for a test")

    def send(self, documents: Sequence[Document]) -> list[int]:
        """New documents, as the internet bank writes them. Returns their ids."""
        clients = {(one.client_code, f"Клієнт {one.client_code}") for one in documents}
        with self.app_login.transaction() as cursor:
            cursor.executemany(
                """
                INSERT INTO clients (code, name)
                SELECT :1, :2 FROM dual WHERE NOT EXISTS (SELECT 1 FROM clients WHERE code = :3)
                """,
                [(code, name, code) for code, name in sorted(clients)],
            )
            ids = cursor.var(int, arraysize=len(documents))
            cursor.setinputsizes(*[None] * 7, ids)
            cursor.executemany(
                """
                INSERT INTO documents
                    (client_code, payee_iban, payee_tax_id, amount, purpose, channel, submitted_at)
                VALUES (:1, :2, :3, :4, :5, :6, :7)
                RETURNING id INTO :8
                """,
                [
                    (
                        one.client_code,
                        one.payee_iban,
                        one.payee_tax_id,
                        one.amount,
                        one.purpose,
                        one.channel,
                        one.submitted_at,
                    )
                    for one in documents
                ],
            )
            return [ids.getvalue(row)[0] for row in range(len(documents))]

    def query(self, statement: str, **values: Any) -> list[tuple[Any, ...]]:
        with self.admin.transaction() as cursor:
            cursor.execute(statement, values)
            return list(cursor.fetchall())


def recent(environment: OracleEnvironment, minutes: int = 5, **fields: Any) -> Document:
    """A document that was submitted a few minutes ago, by the clock of the database."""
    return document(submitted_at=environment.now() - timedelta(minutes=minutes), **fields)
