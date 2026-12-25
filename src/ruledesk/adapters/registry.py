"""What the desk remembers, in Oracle. A change is one JSON record with a revision: whoever saves
an old one is told so, and starts over.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Any

import oracledb
from pydantic import TypeAdapter

from ruledesk.adapters.oracle import Database, is_busy
from ruledesk.core.change import Change, Check, Stage, Target
from ruledesk.core.model import RuleSet, digest_of, read_content
from ruledesk.core.text import Blocks
from ruledesk.ports import Event, StaleChangeError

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
            if change.revision == 0 and is_busy(error):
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
