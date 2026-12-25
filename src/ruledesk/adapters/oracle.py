"""Connections to Oracle, set up the same way everywhere.

Moments are the reason for most of this file. The driver binds an aware datetime by its wall clock
and drops the zone, and it reads a value with a zone the same way: three hours are gone without a
word. So a naive datetime is refused here, an aware one goes to a session whose zone is UTC, and
queries read moments with SYS_EXTRACT_UTC.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import oracledb

oracledb.defaults.fetch_lobs = False  # content comes as text, not as a locator to read later

# What the database says when somebody else was faster, and trying again is the answer.
_BUSY = frozenset({54, 60, 8177, 30006})  # NOWAIT, deadlock, serialize, WAIT ran out
_BROKEN_KEY = re.compile(r"ORA-00001:[^(]*\((?:\w+\.)?(\w+)\)")


@dataclass(frozen=True, slots=True)
class Login:
    """Where a database is and who logs in there. Can be sent to another process."""

    dsn: str
    user: str
    password: str = field(repr=False)
    schema: str


class Database:
    def __init__(self, login: Login, connections: int = 2, timeout_seconds: int = 60) -> None:
        self._schema = login.schema
        self._timeout_ms = timeout_seconds * 1000
        self._pool = oracledb.create_pool(
            user=login.user,
            password=login.password,
            dsn=login.dsn,
            min=0,
            max=connections,
            getmode=oracledb.POOL_GETMODE_TIMEDWAIT,
            wait_timeout=self._timeout_ms,
            tcp_connect_timeout=10,
            session_callback=self._prepare,
        )

    def _prepare(self, connection: oracledb.Connection, _: str) -> None:
        connection.current_schema = self._schema
        connection.inputtypehandler = _to_utc
        connection.outputtypehandler = _read_column
        with connection.cursor() as cursor:
            cursor.execute("ALTER SESSION SET TIME_ZONE = '+00:00'")

    @contextmanager
    def transaction(self) -> Iterator[oracledb.Cursor]:
        """Commits at the end, and rolls back when anything goes wrong on the way."""
        with self._pool.acquire() as connection:
            connection.call_timeout = self._timeout_ms  # for each round trip
            with connection.cursor() as cursor:
                try:
                    yield cursor
                except BaseException:
                    if connection.is_healthy():
                        connection.rollback()
                    raise
                connection.commit()

    def close(self) -> None:
        self._pool.close(force=True)


def is_busy(error: oracledb.Error) -> bool:
    """Somebody else was faster. The same work can be tried again."""
    return code_of(error) in _BUSY


def broken_key(error: oracledb.Error) -> str | None:
    """The unique key that a row would have broken. Whether that is a race or a mistake depends on
    the key: a row of somebody who was faster, or one that will be in the way forever."""
    found = _BROKEN_KEY.search(str(error))
    return found.group(1).upper() if found else None


def code_of(error: oracledb.Error) -> int:
    return int(getattr(error.args[0], "code", 0)) if error.args else 0


def _to_utc(cursor: oracledb.Cursor, value: Any, arraysize: int) -> oracledb.Var | None:
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        raise ValueError(f"{value} has no time zone, so nobody knows which moment it is")
    return cursor.var(
        oracledb.DB_TYPE_TIMESTAMP,
        arraysize=arraysize,
        inconverter=_wall_clock_in_utc,
    )


def _wall_clock_in_utc(moment: datetime | None) -> datetime | None:
    """Rows of one batch may have a moment or none."""
    return None if moment is None else moment.astimezone(UTC).replace(tzinfo=None)


def _read_column(cursor: oracledb.Cursor, column: oracledb.FetchInfo) -> oracledb.Var | None:
    if column.is_json:
        # The driver would parse it, and the text itself is needed: a digest is about every letter.
        return cursor.var(oracledb.DB_TYPE_LONG, arraysize=cursor.arraysize)
    if column.type_code in (oracledb.DB_TYPE_TIMESTAMP_TZ, oracledb.DB_TYPE_TIMESTAMP_LTZ):
        raise TypeError(f"read {column.name} with SYS_EXTRACT_UTC, the driver loses its time zone")
    if column.type_code is not oracledb.DB_TYPE_TIMESTAMP:
        return None
    return cursor.var(
        oracledb.DB_TYPE_TIMESTAMP,
        arraysize=cursor.arraysize,
        outconverter=lambda moment: moment.replace(tzinfo=UTC),
    )
