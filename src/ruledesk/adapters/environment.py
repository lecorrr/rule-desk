"""One environment of the bank, test or production, as the desk sees it: which rules are in force
there, and what the engine decided. The desk can read documents and decisions, and change neither.
"""

from __future__ import annotations

import oracledb

from ruledesk.adapters.oracle import Database, code_of
from ruledesk.core.change import Rollout
from ruledesk.core.flow import InForce
from ruledesk.core.model import RuleSet, read_content
from ruledesk.ports import SwitchRejectedError

_REFUSALS = (20101, 20102, 20103)
"""See the package `rule_switching`."""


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


_SWITCHES = """
    SELECT s.no, s.digest, b.digest,
           CASE s.kind WHEN 'rollout' THEN s.release_no END,
           CASE s.kind WHEN 'rollback' THEN s.release_no END,
           s.reason, SYS_EXTRACT_UTC(s.switched_at)
    FROM rule_switches s
    LEFT JOIN rule_switches b ON b.no = s.no - 1
"""
