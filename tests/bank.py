"""A bank database for tests: empty at the start, with a few ways to put something in."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ruledesk.adapters.oracle import Database

_TABLES = (
    "known_payees",
    "documents",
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

    def query(self, statement: str, **values: Any) -> list[tuple[Any, ...]]:
        with self.admin.transaction() as cursor:
            cursor.execute(statement, values)
            return list(cursor.fetchall())
