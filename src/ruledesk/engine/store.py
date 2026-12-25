"""The engine's side of the bank's database."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, date

import oracledb

from ruledesk.adapters.oracle import Database
from ruledesk.core.deciding import Posted
from ruledesk.core.model import KYIV, Action, Document, Facts, RuleSet, read_content
from ruledesk.engine.batch import Outcome, Waiting, Work
from ruledesk.errors import RuleDeskError

_STATUS = {Action.POST: "posted", Action.REVIEW: "in_review", Action.REJECT: "rejected"}


_TAKE = "SELECT decided FROM clients WHERE code = :code FOR UPDATE SKIP LOCKED"
_TAKE_WAITING = "SELECT decided FROM clients WHERE code = :code FOR UPDATE WAIT 1"


class NoRulesError(RuleDeskError):
    """Nobody has put any rules in force here yet."""


class EngineStore:
    def __init__(self, database: Database) -> None:
        self._database = database

    def clients_waiting(self, limit: int) -> list[str]:
        """Clients with documents to decide, the longest waiting first."""
        with self._database.transaction() as cursor:
            cursor.execute(
                """
                SELECT client_code
                FROM (
                    SELECT
                        CASE status WHEN 'waiting' THEN client_code END AS client_code,
                        MIN(CASE status WHEN 'waiting' THEN id END) AS oldest
                    FROM documents
                    WHERE CASE status WHEN 'waiting' THEN client_code END IS NOT NULL
                    GROUP BY CASE status WHEN 'waiting' THEN client_code END
                )
                ORDER BY oldest
                FETCH FIRST :limit ROWS ONLY
                """,
                limit=limit,
            )
            return [client_code for (client_code,) in cursor]

    def rules(self, digest: str) -> RuleSet:
        with self._database.transaction() as cursor:
            cursor.execute("SELECT content FROM rule_sets WHERE digest = :digest", digest=digest)
            (content,) = cursor.fetchone()
            return read_content(content, digest)

    @contextmanager
    def work(self, client_code: str, limit: int, *, wait: bool = False) -> Iterator[Claim | None]:
        """The client's next documents, or None when another engine has the client or nothing waits.

        The client and the rules stay locked until the block ends. What was not finished by then is
        as if it had never been started.

        After a crash of Oracle a row can stay locked by a transaction that nobody has any more.
        Oracle undoes it for whoever waits for the row, and SKIP LOCKED never does. So with `wait`
        this waits for a second, and raises when somebody really has the client for longer.
        """
        with self._database.transaction() as cursor:
            cursor.execute(_TAKE_WAITING if wait else _TAKE, code=client_code)
            row = cursor.fetchone()
            work = None if row is None else _read_work(cursor, client_code, row[0], limit)
            yield Claim(cursor, work) if work is not None and work.waiting else None


class Claim:
    """Work that belongs to this engine until its transaction ends."""

    def __init__(self, cursor: oracledb.Cursor, work: Work) -> None:
        self._cursor = cursor
        self.work = work

    def finish(self, outcome: Outcome) -> None:
        """Decisions, totals and statuses, all of them or none."""
        cursor, work = self._cursor, self.work
        cursor.executemany(
            """
            INSERT INTO decisions
                (document_id, client_code, client_no, kyiv_day, switch_no, action, rule_id,
                 payee_paid_since, same_payment_at, decided_at)
            VALUES (:1, :2, :3, :4, :5, :6, :7, :8, :9, :10)
            """,
            [
                (
                    one.document_id,
                    work.client_code,
                    one.client_no,
                    one.day,
                    work.switch,
                    one.decision.action.value,
                    one.decision.rule_id,
                    one.facts.payee_paid_since,
                    one.facts.same_payment_at,
                    work.now,
                )
                for one in outcome.decisions
            ],
        )
        cursor.executemany(
            "UPDATE documents SET status = :1 WHERE id = :2 AND status = 'waiting'",
            [(_STATUS[one.decision.action], one.document_id) for one in outcome.decisions],
        )
        if cursor.rowcount != len(outcome.decisions):
            raise RuntimeError(f"a document of {work.client_code} changed under the client's lock")
        if outcome.posted:
            cursor.executemany(
                """
                MERGE INTO client_days t
                USING (SELECT :1 AS client_code, :2 AS kyiv_day FROM dual) s
                ON (t.client_code = s.client_code AND t.kyiv_day = s.kyiv_day)
                WHEN MATCHED THEN UPDATE SET t.posted_total = :3, t.posted_count = :4
                WHEN NOT MATCHED THEN
                    INSERT (client_code, kyiv_day, posted_total, posted_count)
                    VALUES (s.client_code, s.kyiv_day, :5, :6)
                """,
                [
                    (work.client_code, day, posted.total, posted.count, posted.total, posted.count)
                    for day, posted in outcome.posted.items()
                ],
            )
        if outcome.new_payees:
            cursor.executemany(
                """
                INSERT INTO known_payees (client_code, payee_iban, first_posted_at)
                VALUES (:1, :2, :3)
                """,
                [(work.client_code, payee, work.now) for payee in outcome.new_payees],
            )
        cursor.execute(
            "UPDATE clients SET decided = :decided WHERE code = :code",
            decided=work.decided + len(outcome.decisions),
            code=work.client_code,
        )


def _read_work(cursor: oracledb.Cursor, client_code: str, decided: int, limit: int) -> Work:
    switch, digest = cursor.var(int), cursor.var(str)
    now = cursor.var(oracledb.DB_TYPE_TIMESTAMP)
    cursor.execute(
        "BEGIN rule_reading.hold(:switch, :digest); :now := SYS_EXTRACT_UTC(SYSTIMESTAMP); END;",
        switch=switch,
        digest=digest,
        now=now,
    )
    if switch.getvalue() is None:
        raise NoRulesError("no rules are in force")
    waiting = _read_waiting(cursor, client_code, limit)
    days = {one.document.submitted_at.astimezone(KYIV).date() for one in waiting}
    return Work(
        client_code=client_code,
        decided=decided,
        switch=switch.getvalue(),
        digest=digest.getvalue(),
        now=now.getvalue().replace(tzinfo=UTC),
        waiting=waiting,
        posted=_read_days(cursor, client_code, days),
    )


def _read_waiting(cursor: oracledb.Cursor, client_code: str, limit: int) -> Sequence[Waiting]:
    cursor.arraysize = cursor.prefetchrows = limit + 1
    cursor.execute(
        """
        SELECT
            d.id,
            d.payee_iban,
            d.payee_tax_id,
            d.amount,
            d.purpose,
            d.channel,
            SYS_EXTRACT_UTC(d.submitted_at),
            SYS_EXTRACT_UTC(k.first_posted_at),
            (
                SELECT SYS_EXTRACT_UTC(p.submitted_at)
                FROM documents p
                WHERE p.client_code = d.client_code
                  AND p.payee_iban = d.payee_iban
                  AND p.amount = d.amount
                  AND p.id < d.id
                ORDER BY p.id DESC
                FETCH FIRST 1 ROW ONLY
            )
        FROM documents d
        LEFT JOIN known_payees k ON k.client_code = d.client_code AND k.payee_iban = d.payee_iban
        WHERE CASE d.status WHEN 'waiting' THEN d.client_code END = :client_code
        ORDER BY CASE d.status WHEN 'waiting' THEN d.id END
        FETCH FIRST :limit ROWS ONLY
        """,
        client_code=client_code,
        limit=limit,
    )
    return [
        Waiting(
            Document(
                id=number,
                client_code=client_code,
                payee_iban=payee_iban,
                payee_tax_id=payee_tax_id,
                amount=amount,
                purpose=purpose,
                channel=channel,
                submitted_at=submitted_at,
            ),
            Facts(payee_paid_since=paid_since, same_payment_at=same_payment_at),
        )
        for (
            number,
            payee_iban,
            payee_tax_id,
            amount,
            purpose,
            channel,
            submitted_at,
            paid_since,
            same_payment_at,
        ) in cursor
    ]


def _read_days(cursor: oracledb.Cursor, client_code: str, days: set[date]) -> dict[date, Posted]:
    if not days:
        return {}
    cursor.execute(
        """
        SELECT kyiv_day, posted_total, posted_count
        FROM client_days
        WHERE client_code = :client_code AND kyiv_day BETWEEN :first AND :last
        """,
        client_code=client_code,
        first=min(days),
        last=max(days),
    )
    return {day.date(): Posted(total, count) for day, total, count in cursor}
