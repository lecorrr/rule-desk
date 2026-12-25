"""One environment of the bank, test or production, as the desk sees it: which rules are in force
there, and what the engine decided. The desk can read documents and decisions, and change neither.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, datetime

import oracledb

from ruledesk.adapters.oracle import Database, code_of
from ruledesk.core.change import Rollout
from ruledesk.core.deciding import Case, Posted
from ruledesk.core.flow import InForce
from ruledesk.core.model import Action, Decision, Document, Facts, RuleSet, read_content
from ruledesk.core.replay import PastDecision
from ruledesk.ports import Span, SwitchRejectedError

_ROWS_AT_ONCE = 5_000
_REFUSALS = (20101, 20102, 20103)
"""See the package `rule_switching`."""


@dataclass(frozen=True, slots=True)
class Decided:
    """One document with everything that explains its decision."""

    past: PastDecision
    posted: Posted
    """The client's day right before it."""
    status: str
    decided_at: datetime
    digest: str
    release: int | None


class OracleEnvironment:
    def __init__(self, database: Database) -> None:
        self._database = database

    # --- rules

    def in_force(self) -> InForce | None:
        with self._database.transaction() as cursor:
            cursor.execute(f"{_SWITCHES} ORDER BY s.no DESC FETCH FIRST 1 ROW ONLY")
            row = cursor.fetchone()
            return None if row is None else InForce(*row)

    def switches(self) -> list[InForce]:
        with self._database.transaction() as cursor:
            cursor.execute(f"{_SWITCHES} ORDER BY s.no")
            return [InForce(*row) for row in cursor]

    def rules(self, digest: str) -> RuleSet:
        with self._database.transaction() as cursor:
            cursor.execute("SELECT content FROM rule_sets WHERE digest = :digest", digest=digest)
            row = cursor.fetchone()
        if row is None:
            raise LookupError(f"no rule set {digest[:12]} here")
        return read_content(row[0], digest)

    def start(self, rules: RuleSet, reason: str) -> Rollout:
        """The first rules of an environment that has none."""
        return self._switch("first", None, rules, None, reason)

    def roll_out(self, release: int, rules: RuleSet, expected: str, reason: str) -> Rollout:
        """Can be repeated: the same release is put in force once."""
        return self._switch("rollout", release, rules, expected, reason)

    def roll_back(self, release: int, rules: RuleSet, expected: str, reason: str) -> Rollout:
        """The bank's database refuses other rules than those that the release has replaced."""
        return self._switch("rollback", release, rules, expected, reason)

    def _switch(
        self, kind: str, release: int | None, rules: RuleSet, expected: str | None, reason: str
    ) -> Rollout:
        try:
            with self._database.transaction() as cursor:
                cursor.setinputsizes(content=oracledb.DB_TYPE_CLOB)
                cursor.execute(
                    "BEGIN rule_switching.store(:digest, :content); END;",
                    digest=rules.digest,
                    content=rules.content,
                )
            with self._database.transaction() as cursor:
                switch = cursor.callfunc(
                    "rule_switching.put_in_force",
                    int,
                    [kind, release, rules.digest, expected, reason[:400]],
                )
        except oracledb.DatabaseError as error:
            if code_of(error) in _REFUSALS:
                raise SwitchRejectedError(str(error).splitlines()[0]) from error
            raise
        with self._database.transaction() as cursor:
            cursor.execute(
                """
                SELECT SYS_EXTRACT_UTC(s.switched_at), b.digest
                FROM rule_switches s
                LEFT JOIN rule_switches b ON b.no = s.no - 1
                WHERE s.no = :no
                """,
                no=switch,
            )
            since, previous = cursor.fetchone()
        return Rollout(switch=switch, previous=previous or rules.digest, since=since)

    # --- documents

    def history(
        self, first: date, last: date, part: int = 0, parts: int = 1
    ) -> Iterator[PastDecision]:
        """Decisions about the documents of whole days, client by client, each client's in their
        order. With `parts`, only the clients of one part, so that several processes can share."""
        with self._database.transaction() as cursor:
            cursor.arraysize = cursor.prefetchrows = _ROWS_AT_ONCE
            cursor.execute(
                f"""
                SELECT {_PAST}
                FROM decisions c
                JOIN documents d ON d.id = c.document_id
                WHERE c.kyiv_day BETWEEN :first AND :last
                  AND ORA_HASH(c.client_code, :highest) = :part
                ORDER BY c.client_code, c.client_no
                """,  # noqa: S608 - a constant list of columns
                first=first,
                last=last,
                highest=parts - 1,
                part=part,
            )
            for row in cursor:
                yield _past(row)

    def span(self, switch: int) -> Span:
        with self._database.transaction() as cursor:
            cursor.execute(
                """
                SELECT COUNT(*), MIN(c.kyiv_day), MIN(SYS_EXTRACT_UTC(d.submitted_at))
                FROM decisions c
                JOIN documents d ON d.id = c.document_id
                WHERE c.switch_no = :switch
                """,
                switch=switch,
            )
            decided, first_day, first_submitted = cursor.fetchone()
            return Span(decided, first_day and first_day.date(), first_submitted)

    def first_day(self) -> date | None:
        with self._database.transaction() as cursor:
            cursor.execute("SELECT MIN(kyiv_day) FROM decisions")
            (first,) = cursor.fetchone()
            return first and first.date()  # type: ignore[no-any-return]  # rows have no types

    def oldest_waiting(self) -> datetime | None:
        """When the oldest document without a decision was submitted."""
        with self._database.transaction() as cursor:
            cursor.execute(
                """
                SELECT MIN(SYS_EXTRACT_UTC(submitted_at))
                FROM documents
                WHERE CASE status WHEN 'waiting' THEN client_code END IS NOT NULL
                """
            )
            (oldest,) = cursor.fetchone()
            return oldest  # type: ignore[no-any-return]  # the driver has no types for rows

    def now(self) -> datetime:
        """The clock by which decisions and switches are dated."""
        with self._database.transaction() as cursor:
            cursor.execute("SELECT SYS_EXTRACT_UTC(SYSTIMESTAMP) FROM dual")
            (now,) = cursor.fetchone()
            return now  # type: ignore[no-any-return]  # the driver has no types for rows

    def decided(self, document_id: int) -> Decided | None:
        with self._database.transaction() as cursor:
            cursor.execute(
                f"""
                SELECT {_PAST}, day.total, day.count, d.status, SYS_EXTRACT_UTC(c.decided_at),
                       s.digest, CASE s.kind WHEN 'rollout' THEN s.release_no END
                FROM decisions c
                JOIN documents d ON d.id = c.document_id
                JOIN rule_switches s ON s.no = c.switch_no
                CROSS APPLY (
                    SELECT COALESCE(SUM(p.amount), 0) AS total, COUNT(*) AS count
                    FROM decisions e
                    JOIN documents p ON p.id = e.document_id
                    WHERE e.kyiv_day = c.kyiv_day
                      AND e.client_code = c.client_code
                      AND e.client_no < c.client_no
                      AND e.action = 'post'
                ) day
                WHERE c.document_id = :id
                """,  # noqa: S608 - a constant list of columns
                id=document_id,
            )
            row = cursor.fetchone()
            return None if row is None else Decided(_past(row[:-6]), Posted(*row[-6:-4]), *row[-4:])


_SWITCHES = """
    SELECT s.no, s.digest, b.digest,
           CASE s.kind WHEN 'rollout' THEN s.release_no END,
           CASE s.kind WHEN 'rollback' THEN s.release_no END,
           s.reason, SYS_EXTRACT_UTC(s.switched_at)
    FROM rule_switches s
    LEFT JOIN rule_switches b ON b.no = s.no - 1
"""

_PAST = """
    d.id, d.client_code, d.payee_iban, d.payee_tax_id, d.amount, d.purpose, d.channel,
    SYS_EXTRACT_UTC(d.submitted_at), SYS_EXTRACT_UTC(c.payee_paid_since),
    SYS_EXTRACT_UTC(c.same_payment_at), c.action, c.rule_id, c.switch_no
"""


def _past(row: tuple[object, ...]) -> PastDecision:
    *document, paid_since, same_payment_at, action, rule_id, switch = row
    facts = Facts(paid_since, same_payment_at)  # type: ignore[arg-type]  # rows have no types
    return PastDecision(
        Case(Document(*document), facts),  # type: ignore[arg-type]
        Decision(Action(action), rule_id),  # type: ignore[arg-type]
        switch,  # type: ignore[arg-type]
    )
