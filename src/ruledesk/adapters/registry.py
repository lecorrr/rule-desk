"""What the desk remembers, in Oracle. A change is one JSON record with a revision: whoever saves
an old one is told so, and starts over.
"""

from __future__ import annotations

from collections.abc import Collection, Iterator
from contextlib import contextmanager
from typing import Any

import oracledb
from pydantic import TypeAdapter

from ruledesk.adapters.oracle import Database, broken_key
from ruledesk.core.change import Change, Check, DeliveryState, Stage, Target
from ruledesk.core.model import RuleSet, digest_of, read_content
from ruledesk.core.text import Blocks
from ruledesk.ports import Delivery, Event, StaleChangeError

_BLOCKS: TypeAdapter[Blocks] = TypeAdapter(Blocks)


class OracleRegistry:
    def __init__(self, database: Database) -> None:
        self._database = database

    # --- changes

    def change(self, pull_request: int) -> Change | None:
        found = self._select("WHERE c.pull_request = :pull_request", pull_request=pull_request)
        return found[0] if found else None

    def changes(self, stages: Collection[Stage]) -> list[Change]:
        names = {f"stage{place}": stage.value for place, stage in enumerate(sorted(stages))}
        places = ", ".join(f":{name}" for name in names)
        return self._select(f"WHERE c.stage IN ({places}) ORDER BY c.pull_request", **names)

    def releases(self, limit: int) -> list[Change]:
        return self._select(
            """
            WHERE c.release_no IS NOT NULL
            ORDER BY c.release_no DESC
            FETCH FIRST :limit ROWS ONLY
            """,
            limit=limit,
        )

    def _select(self, rest: str, **values: Any) -> list[Change]:
        with self._database.transaction() as cursor:
            cursor.execute(
                f"""
                SELECT c.revision, c.record, k.result
                FROM changes c
                LEFT JOIN checks k ON k.digest = c.check_digest
                {rest}
                """,  # noqa: S608 - every caller passes a constant
                values,
            )
            return [_change(*row) for row in cursor]

    def save(self, change: Change, summary: str, issue_comment: Blocks | None) -> Change:
        record = change.model_dump_json(exclude={"check", "revision"})
        comment = None if issue_comment is None else _BLOCKS.dump_json(issue_comment).decode()
        try:
            with self._database.transaction() as cursor:
                digest = _keep_check(cursor, change)
                if change.revision == 0:
                    _insert(cursor, change.pull_request, record, digest)
                else:
                    _update(cursor, change, record, digest)
                cursor.execute(
                    """
                    INSERT INTO events (pull_request, happened_at, stage, summary, issue_comment)
                    VALUES (:pull_request, :at, :stage, :summary, :text)
                    """,
                    pull_request=change.pull_request,
                    at=change.updated_at,
                    stage=change.stage.value,
                    summary=summary[:1000],
                    text=comment,
                )
        except oracledb.IntegrityError as error:
            if change.revision == 0 and broken_key(error) is not None:
                raise StaleChangeError(f"pull request {change.pull_request} is known") from error
            raise
        return change.model_copy(update={"revision": change.revision + 1})

    def next_release(self) -> int:
        with self._database.transaction() as cursor:
            cursor.execute("SELECT release_numbers.NEXTVAL FROM dual")
            (number,) = cursor.fetchone()
            return int(number)

    # --- rules

    def save_rules(self, rules: RuleSet) -> None:
        with self._database.transaction() as cursor:
            _keep(cursor, "rule_sets", rules.digest, rules.content)

    def rules(self, digest: str) -> RuleSet | None:
        with self._database.transaction() as cursor:
            cursor.execute("SELECT content FROM rule_sets WHERE digest = :digest", digest=digest)
            row = cursor.fetchone()
            return None if row is None else read_content(row[0], digest)

    # --- what the products got

    def events(self, pull_request: int, after: int) -> list[Event]:
        with self._database.transaction() as cursor:
            cursor.execute(
                """
                SELECT id, SYS_EXTRACT_UTC(happened_at), stage, summary, issue_comment
                FROM events
                WHERE pull_request = :pull_request AND id > :after
                ORDER BY id
                """,
                pull_request=pull_request,
                after=after,
            )
            return [
                Event(number, at, Stage(stage), summary, text and _BLOCKS.validate_json(text))
                for number, at, stage, summary, text in cursor
            ]

    def delivery_state(self, pull_request: int, target: Target) -> DeliveryState:
        with self._database.transaction() as cursor:
            cursor.execute(
                """
                SELECT state FROM deliveries WHERE pull_request = :pull_request AND target = :target
                """,
                pull_request=pull_request,
                target=target.value,
            )
            row = cursor.fetchone()
            return DeliveryState() if row is None else DeliveryState.model_validate_json(row[0])

    def pending_deliveries(self, target: Target) -> list[Delivery]:
        with self._database.transaction() as cursor:
            cursor.execute(
                """
                SELECT d.pull_request, d.state, d.failures
                FROM deliveries d
                JOIN changes c ON c.pull_request = d.pull_request
                WHERE d.target = :target
                  AND d.revision < c.revision
                  AND (d.not_before IS NULL OR d.not_before <= SYSTIMESTAMP)
                ORDER BY d.not_before NULLS FIRST, d.pull_request
                """,
                target=target.value,
            )
            return [
                Delivery(number, DeliveryState.model_validate_json(state), failures)
                for number, state, failures in cursor
            ]

    def mark_delivered(
        self, pull_request: int, target: Target, revision: int, state: DeliveryState
    ) -> None:
        with self._database.transaction() as cursor:
            cursor.execute(
                """
                UPDATE deliveries
                SET revision = :revision, state = :state,
                    failures = 0, not_before = NULL, last_error = NULL
                WHERE pull_request = :pull_request AND target = :target AND revision <= :revision
                """,
                revision=revision,
                state=state.model_dump_json(),
                pull_request=pull_request,
                target=target.value,
            )

    def mark_failed(self, pull_request: int, target: Target, error: str, wait_seconds: int) -> None:
        with self._database.transaction() as cursor:
            cursor.execute(
                """
                UPDATE deliveries
                SET failures = failures + 1,
                    not_before = SYSTIMESTAMP + NUMTODSINTERVAL(:wait_seconds, 'SECOND'),
                    last_error = :error
                WHERE pull_request = :pull_request AND target = :target
                """,
                wait_seconds=wait_seconds,
                error=error[:1000],
                pull_request=pull_request,
                target=target.value,
            )

    # --- one desk at a time

    @contextmanager
    def desk_lock(self) -> Iterator[HeldLock | None]:
        """Oracle frees the lock when the session ends, however that happens."""
        with self._database.transaction() as cursor:
            handle, result = cursor.var(str), cursor.var(int)
            cursor.execute(
                """
                DECLARE
                    l_handle VARCHAR2(128);
                BEGIN
                    dbms_lock.allocate_unique_autonomous('rule-desk', l_handle);
                    :result := dbms_lock.request(l_handle, dbms_lock.x_mode, 0, FALSE);
                    :handle := l_handle;
                END;
                """,
                handle=handle,
                result=result,
            )
            if result.getvalue() != 0:
                yield None
                return
            try:
                yield HeldLock(cursor)
            finally:
                if cursor.connection.is_healthy():  # its session goes back to the pool, alive
                    cursor.execute("BEGIN :r := dbms_lock.release(:h); END;", r=result, h=handle)


class HeldLock:
    def __init__(self, cursor: oracledb.Cursor) -> None:
        self._cursor = cursor

    def check(self) -> None:
        """The lock lives as long as this session, so any answer from it will do."""
        self._cursor.execute("SELECT 1 FROM dual")
        self._cursor.fetchone()


# --- statements


def _change(revision: int, record: str, result: str | None) -> Change:
    check = None if result is None else Check.model_validate_json(result)
    change = Change.model_validate_json(record)
    return change.model_copy(update={"revision": revision, "check": check})


def _keep_check(cursor: oracledb.Cursor, change: Change) -> str | None:
    if change.check is None:
        return None
    result = change.check.model_dump_json()
    digest = digest_of(result)
    _keep(cursor, "checks", digest, result)
    return digest


def _keep(cursor: oracledb.Cursor, table: str, digest: str, content: str) -> None:
    """Adds a row under its digest, unless it is there. What it holds never changes."""
    cursor.execute(
        f"SELECT 1 FROM {table} WHERE digest = :digest",  # noqa: S608 - the callers pass constants
        digest=digest,
    )
    if cursor.fetchone() is not None:
        return
    # In one statement, INSERT ... SELECT, Oracle takes no text of more than 32,767 bytes.
    cursor.execute(
        f"INSERT INTO {table} VALUES (:digest, :content)",  # noqa: S608
        digest=digest,
        content=content,
    )


def _insert(cursor: oracledb.Cursor, pull_request: int, record: str, digest: str | None) -> None:
    cursor.execute(
        """
        INSERT INTO changes (pull_request, revision, record, check_digest)
        VALUES (:pull_request, 1, :record, :digest)
        """,
        pull_request=pull_request,
        record=record,
        digest=digest,
    )
    cursor.executemany(
        "INSERT INTO deliveries (pull_request, target) VALUES (:1, :2)",
        [(pull_request, target.value) for target in Target],
    )


def _update(cursor: oracledb.Cursor, change: Change, record: str, digest: str | None) -> None:
    cursor.execute(
        """
        UPDATE changes
        SET revision = revision + 1, record = :record, check_digest = :digest
        WHERE pull_request = :pull_request AND revision = :revision
        """,
        record=record,
        digest=digest,
        pull_request=change.pull_request,
        revision=change.revision,
    )
    if cursor.rowcount == 0:
        raise StaleChangeError(f"pull request {change.pull_request} was saved by somebody else")
