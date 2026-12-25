"""What only Oracle can do for the registry: `tests/contract` has the rest."""

from __future__ import annotations

import oracledb
import pytest
from catalog import constraints, departures
from changes import NEW, change

from ruledesk.adapters.oracle import Database, code_of
from ruledesk.adapters.registry import OracleRegistry
from ruledesk.core.change import Stage

# --- one desk


def test_a_desk_that_lost_its_session_finds_out(registry: OracleRegistry, admin: Database) -> None:
    def killed() -> None:
        with registry.desk_lock() as mine:
            assert mine is not None
            with admin.transaction() as cursor:
                cursor.execute(
                    """
                    SELECT s.sid || ',' || s.serial#
                    FROM v$session s
                    JOIN v$lock l ON l.sid = s.sid
                    WHERE s.username = 'REGISTRY_APP' AND l.type = 'UL'
                    """
                )
                (session,) = cursor.fetchone()
                cursor.execute(f"ALTER SYSTEM KILL SESSION '{session}' IMMEDIATE")
            mine.check()

    with pytest.raises(oracledb.Error):
        killed()
    with registry.desk_lock() as another:
        assert another is not None


# --- what the database refuses


def _refusal(database: Database, statement: str) -> str:
    with pytest.raises(oracledb.DatabaseError) as caught, database.transaction() as cursor:
        cursor.execute(statement)
    return str(caught.value)


def _another_change(number: int, record: str) -> str:
    return f"INSERT INTO changes (pull_request, revision, record) VALUES ({number}, 1, '{record}')"


REFUSED = [
    ("RULE_SETS_PK", "INSERT INTO rule_sets SELECT * FROM rule_sets"),
    ("RULE_SETS_DIGEST_IS_SHA256", "INSERT INTO rule_sets VALUES ('x', '{}')"),
    ("RULE_SETS_CONTENT_IS_JSON", "UPDATE rule_sets SET content = 'x'"),
    ("CHECKS_PK", "INSERT INTO checks SELECT * FROM checks"),
    ("CHECKS_DIGEST_IS_SHA256", "INSERT INTO checks VALUES ('x', '{}')"),
    ("CHECKS_RESULT_IS_JSON", "UPDATE checks SET result = 'x'"),
    ("CHANGES_PK", _another_change(7, '{"stage": "done"}')),
    ("CHANGES_ONE_UNDER_WATCH", _another_change(8, '{"stage": "watch"}')),
    (
        "CHANGES_RELEASE_IS_ONE_CHANGE",
        _another_change(8, '{"stage": "done", "release": {"number": 12}}'),
    ),
    ("CHANGES_CHECK_FK", f"UPDATE changes SET check_digest = '{'0' * 64}'"),
    ("CHANGES_RECORD_IS_JSON", _another_change(8, '{"stage": "done", "x": 1')),
    ("CHANGES_STAGE_IS_KNOWN", _another_change(8, "{}")),
    ("CHANGES_STAGE_IS_KNOWN", _another_change(8, '{"stage": "lost"}')),
    ("CHANGES_REVISION_IS_A_COUNT", "UPDATE changes SET revision = 0"),
    ("EVENTS_CHANGE_FK", "UPDATE events SET pull_request = 99"),
    ("EVENTS_STAGE_IS_KNOWN", "UPDATE events SET stage = 'lost'"),
    ("EVENTS_ISSUE_COMMENT_IS_JSON", "UPDATE events SET issue_comment = 'x'"),
    ("DELIVERIES_PK", "INSERT INTO deliveries SELECT * FROM deliveries"),
    ("DELIVERIES_CHANGE_FK", "UPDATE deliveries SET pull_request = 99"),
    ("DELIVERIES_TARGET_IS_KNOWN", "UPDATE deliveries SET target = 'telegram'"),
    ("DELIVERIES_COUNTS_ARE_COUNTS", "UPDATE deliveries SET failures = -1"),
    ("DELIVERIES_COUNTS_ARE_COUNTS", "UPDATE deliveries SET revision = -1"),
    ("DELIVERIES_STATE_IS_JSON", "UPDATE deliveries SET state = 'x'"),
]


@pytest.mark.parametrize(("constraint", "statement"), REFUSED)
def test_the_database_refuses_what_makes_no_sense(
    registry: OracleRegistry, registry_admin: Database, constraint: str, statement: str
) -> None:
    """Pull request 7 with release 12 is under watch."""
    registry.save_rules(NEW)
    registry.save(change(Stage.WATCH), "щось", None)
    assert f"REGISTRY.{constraint})" in _refusal(registry_admin, statement)


def test_every_constraint_is_among_those_above(admin: Database) -> None:
    given_out_by_oracle = {"EVENTS_PK"}
    named = {constraint for constraint, _ in REFUSED}
    assert constraints(admin, "REGISTRY") == named | given_out_by_oracle


def test_the_tables_keep_to_the_conventions(admin: Database) -> None:
    assert departures(admin, "REGISTRY") == []


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE events SET summary = 'інакше'",
        "DELETE FROM events",
        "UPDATE checks SET result = '{}'",
        "UPDATE rule_sets SET content = '{}'",
        "DELETE FROM changes",
        "TRUNCATE TABLE events",
    ],
)
def test_the_desk_cannot_rewrite_history(registry_login: Database, statement: str) -> None:
    with pytest.raises(oracledb.DatabaseError) as caught, registry_login.transaction() as cursor:
        cursor.execute(statement)
    assert code_of(caught.value) in (942, 1031, 41900), caught.value
