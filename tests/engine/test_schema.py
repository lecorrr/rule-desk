"""What the bank's database refuses, whatever the programs do."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import oracledb
import pytest
from bank import Bank, recent
from catalog import constraints, departures
from samples import iban, rule, rule_set

from ruledesk.adapters.oracle import Database, code_of
from ruledesk.ports import SwitchRejectedError

FIRST = rule_set(rule("first", amount={"at_most": "1.00"}))
SECOND = rule_set(rule("second", amount={"at_most": "2.00"}))
THIRD = rule_set(rule("third", amount={"at_most": "3.00"}))


# --- putting rules in force


def test_the_last_switch_is_in_force(bank: Bank) -> None:
    now = bank.environment
    assert now.in_force() is None
    now.start(FIRST, "the beginning")
    rollout = now.roll_out(7, SECOND, FIRST.digest, "RULE-7")
    assert (rollout.switch, rollout.previous) == (2, FIRST.digest)
    found = now.in_force()
    assert found is not None
    assert (found.digest, found.release, found.since) == (SECOND.digest, 7, rollout.since)
    now.roll_back(7, FIRST, SECOND.digest, "a surprise")
    found = now.in_force()
    assert found is not None
    assert (found.switch, found.digest, found.release) == (3, FIRST.digest, None)
    assert [(one.switch, one.digest, one.previous) for one in now.switches()] == [
        (1, FIRST.digest, None),
        (2, SECOND.digest, FIRST.digest),
        (3, FIRST.digest, SECOND.digest),
    ]
    assert now.switches()[-1] == found
    assert now.rules(SECOND.digest) == SECOND


def test_a_switch_that_is_asked_for_again_happens_once(bank: Bank) -> None:
    now = bank.environment
    now.start(FIRST, "the beginning")
    once = now.roll_out(7, SECOND, FIRST.digest, "RULE-7")
    assert now.roll_out(7, SECOND, FIRST.digest, "RULE-7") == once
    now.roll_back(7, FIRST, SECOND.digest, "a surprise")
    # a late repetition of the rollout must not bring the release back
    assert now.roll_out(7, SECOND, FIRST.digest, "RULE-7") == once
    found = now.in_force()
    assert found is not None
    assert found.digest == FIRST.digest


@pytest.mark.parametrize(
    ("release", "expected", "message"),
    [
        (8, THIRD.digest, "in force is"),  # somebody else changed the rules meanwhile
        (7, FIRST.digest, "release 7 was already switched"),  # with other rules than now
    ],
)
def test_a_switch_from_a_wrong_belief_is_refused(
    bank: Bank, release: int, expected: str, message: str
) -> None:
    now = bank.environment
    now.start(FIRST, "the beginning")
    now.roll_out(7, SECOND, FIRST.digest, "RULE-7")
    with pytest.raises(SwitchRejectedError, match=message):
        now.roll_out(release, THIRD, expected, "RULE-8")
    assert len(now.switches()) == 2


def test_a_caller_that_freezes_after_a_switch_holds_nobody_up(bank: Bank) -> None:
    bank.start(FIRST)
    switching = ["rollout", 7, SECOND.digest, FIRST.digest, "RULE-7"]
    with bank.desk_login.transaction() as frozen, bank.engine_login.transaction() as engine:
        store = "BEGIN rule_switching.store(:digest, :content); END;"
        frozen.execute(store, digest=SECOND.digest, content=SECOND.content)
        frozen.callfunc("rule_switching.put_in_force", int, switching)
        engine.connection.call_timeout = 5_000
        switch, digest = engine.var(int), engine.var(str)
        engine.execute("BEGIN rule_reading.hold(:1, :2); END;", [switch, digest])
        assert (switch.getvalue(), digest.getvalue()) == (2, SECOND.digest)


def test_an_environment_starts_once(bank: Bank) -> None:
    bank.environment.start(FIRST, "the beginning")
    with pytest.raises(SwitchRejectedError, match="expected was nothing"):
        bank.environment.start(SECOND, "again")


def test_content_that_was_changed_is_not_read(bank: Bank) -> None:
    now = bank.environment
    now.start(FIRST, "the beginning")
    with bank.admin.transaction() as cursor:
        cursor.execute("UPDATE rule_sets SET content = REPLACE(content, '1.00', '9.00')")
    with pytest.raises(ValueError, match="does not have that digest"):
        now.rules(FIRST.digest)


# --- moments


def test_a_moment_is_the_same_whatever_zone_it_was_written_in(bank: Bank) -> None:
    bank.start(FIRST)
    bank.send([recent(bank.environment)])
    with bank.admin.transaction() as cursor:
        cursor.execute("ALTER SESSION SET TIME_ZONE = 'Europe/Kyiv'")
        try:
            cursor.execute("UPDATE documents SET submitted_at = TIMESTAMP '2026-10-14 12:00:00'")
        finally:
            cursor.execute("ALTER SESSION SET TIME_ZONE = '+00:00'")
    assert bank.environment.oldest_waiting() == datetime(2026, 10, 14, 9, 0, tzinfo=UTC)


def test_the_adapter_refuses_what_the_driver_would_get_wrong(bank: Bank) -> None:
    with bank.admin.transaction() as cursor:
        with pytest.raises(ValueError, match="has no time zone"):
            cursor.execute("SELECT :moment FROM dual", moment=datetime(2026, 10, 14))  # noqa: DTZ001
        with pytest.raises(TypeError, match="read NOW with SYS_EXTRACT_UTC"):
            cursor.execute("SELECT SYSTIMESTAMP AS now FROM dual")


# --- constraints and rights


def _refusal(database: Database, statement: str, **values: Any) -> tuple[int, str]:
    with pytest.raises(oracledb.DatabaseError) as caught, database.transaction() as cursor:
        cursor.execute(statement, values)
    return code_of(caught.value), str(caught.value)


@pytest.fixture
def decided(bank: Bank) -> Bank:
    """Two documents of one client: the first is posted, the second waits for a person. Then a
    release with other rules."""
    rules = rule_set(rule("once", today={"count_at_most": 1}))
    bank.start(rules)
    now = bank.environment
    bank.send([recent(now, amount=500), recent(now, amount=700, payee_iban=iban(2))])
    bank.engine().run_once()
    now.roll_out(7, SECOND, rules.digest, "RULE-7")
    return bank


_COPY = """
    INSERT INTO decisions
        (document_id, client_code, client_no, kyiv_day, switch_no, action, rule_id)
    SELECT {document_id}, client_code, {client_no}, kyiv_day, switch_no, action, rule_id
    FROM decisions WHERE client_no = 1
"""
_AGAIN = """
    INSERT INTO rule_switches (no, kind, digest, release_no, reason)
    SELECT {no}, kind, digest, release_no, reason FROM rule_switches WHERE no = 2
"""

REFUSED = [
    ("CLIENTS_PK", "INSERT INTO clients SELECT * FROM clients"),
    ("CLIENTS_CODE_IS_A_CODE", "UPDATE clients SET code = '1234567'"),
    ("CLIENTS_DECIDED_IS_A_COUNT", "UPDATE clients SET decided = -1"),
    ("DOCUMENTS_CLIENT_FK", "UPDATE documents SET client_code = '99999999'"),
    ("DOCUMENTS_PAYEE_IBAN_IS_UKRAINIAN", "UPDATE documents SET payee_iban = 'PL123'"),
    ("DOCUMENTS_PAYEE_TAX_ID_IS_A_CODE", "UPDATE documents SET payee_tax_id = 'x'"),
    ("DOCUMENTS_AMOUNT_IS_POSITIVE", "UPDATE documents SET amount = 0"),
    ("DOCUMENTS_CHANNEL_IS_KNOWN", "UPDATE documents SET channel = 'fax'"),
    ("DOCUMENTS_STATUS_IS_KNOWN", "UPDATE documents SET status = 'lost'"),
    ("KNOWN_PAYEES_PK", "INSERT INTO known_payees SELECT * FROM known_payees"),
    ("KNOWN_PAYEES_CLIENT_FK", "UPDATE known_payees SET client_code = '99999999'"),
    ("RULE_SETS_PK", "INSERT INTO rule_sets SELECT * FROM rule_sets"),
    ("RULE_SETS_DIGEST_IS_SHA256", "UPDATE rule_sets SET digest = 'x'"),
    ("RULE_SETS_CONTENT_IS_JSON", "UPDATE rule_sets SET content = 'x'"),
    ("RULE_SWITCHES_PK", _AGAIN.format(no=2)),
    ("RULE_SWITCHES_ONCE_PER_RELEASE", _AGAIN.format(no=3)),
    ("RULE_SWITCHES_RULE_SET_FK", f"UPDATE rule_switches SET digest = '{'0' * 64}'"),
    ("RULE_SWITCHES_KIND_IS_KNOWN", "UPDATE rule_switches SET release_no = 1"),
    ("RULE_SWITCHES_KIND_IS_KNOWN", "UPDATE rule_switches SET no = 9 WHERE no = 1"),
    ("RULE_SWITCHES_KIND_IS_KNOWN", "UPDATE rule_switches SET kind = 'rollout'"),
    ("DECISIONS_PK", _COPY.format(document_id="document_id", client_no=9)),
    ("DECISIONS_DOCUMENT_FK", _COPY.format(document_id=-1, client_no=9)),
    ("DECISIONS_ONE_AT_A_TIME", _COPY.format(document_id=-1, client_no=2)),
    ("DECISIONS_CLIENT_NO_IS_A_COUNT", "UPDATE decisions SET client_no = -client_no"),
    ("DECISIONS_KYIV_DAY_IS_A_DAY", "UPDATE decisions SET kyiv_day = kyiv_day + 0.5"),
    ("DECISIONS_SWITCH_FK", "UPDATE decisions SET switch_no = 9"),
    ("DECISIONS_ACTION_IS_KNOWN", "UPDATE decisions SET action = 'pay'"),
    ("CLIENT_DAYS_PK", "INSERT INTO client_days SELECT * FROM client_days"),
    ("CLIENT_DAYS_CLIENT_FK", "UPDATE client_days SET client_code = '99999999'"),
    ("CLIENT_DAYS_KYIV_DAY_IS_A_DAY", "UPDATE client_days SET kyiv_day = kyiv_day + 0.5"),
    ("CLIENT_DAYS_HOLD_SOMETHING", "UPDATE client_days SET posted_count = 0"),
]


@pytest.mark.parametrize(("constraint", "statement"), REFUSED)
def test_the_database_refuses_what_makes_no_sense(
    decided: Bank, constraint: str, statement: str
) -> None:
    assert f"BANK.{constraint})" in _refusal(decided.admin, statement)[1]


def test_every_constraint_is_among_those_above(bank: Bank) -> None:
    given_out_by_oracle = {"DOCUMENTS_PK"}
    named = {constraint for constraint, _ in REFUSED}
    assert constraints(bank.admin, "BANK") == named | given_out_by_oracle


def test_the_tables_keep_to_the_conventions(bank: Bank) -> None:
    assert departures(bank.admin, "BANK") == []


NO_SUCH_THING, NO_RIGHT, NOT_DECLARED = 942, 41900, 6550


@pytest.mark.parametrize(
    ("user", "statement"),
    [
        ("engine", "INSERT INTO rule_sets (digest, content) VALUES ('x', '{}')"),
        ("engine", "DELETE FROM rule_switches"),
        ("engine", "BEGIN rule_switching.store('x', '{}'); END;"),
        ("engine", "UPDATE decisions SET rule_id = 'other'"),
        ("engine", "DELETE FROM decisions"),
        ("engine", "UPDATE documents SET amount = 1"),
        ("engine", "INSERT INTO clients (code, name) VALUES ('12345678', 'x')"),
        ("desk", "UPDATE documents SET status = 'posted'"),
        ("desk", "UPDATE decisions SET rule_id = 'other'"),
        ("desk", "INSERT INTO rule_sets (digest, content) VALUES ('x', '{}')"),
        ("desk", "DELETE FROM rule_switches"),
        ("desk", "LOCK TABLE documents IN EXCLUSIVE MODE"),
        ("desk", "LOCK TABLE rule_switches IN SHARE MODE"),
        ("desk", "SELECT * FROM known_payees"),
        ("desk", "BEGIN back_office.finish(1, 'posted'); END;"),
        ("bank_app", "BEGIN rule_switching.store('x', '{}'); END;"),
        ("bank_app", "UPDATE documents SET status = 'posted'"),
        ("bank_app", "SELECT * FROM decisions"),
    ],
)
def test_each_user_can_do_its_own_work_and_no_other(bank: Bank, user: str, statement: str) -> None:
    logins = {"engine": bank.engine_login, "desk": bank.desk_login, "bank_app": bank.app_login}
    code, message = _refusal(logins[user], statement)
    assert code in (NO_SUCH_THING, NO_RIGHT, NOT_DECLARED, 1031), message


@pytest.mark.parametrize("user", ["ENGINE", "DESK", "REGISTRY_APP"])
def test_a_session_that_went_silent_ends_after_a_minute(bank: Bank, user: str) -> None:
    """And its locks with it. This only looks whether Oracle would, because a test has no minute."""
    limits = bank.query(
        """
        SELECT p.limit, v.value
        FROM dba_users u
        JOIN dba_profiles p ON p.profile = u.profile AND p.resource_name = 'IDLE_TIME'
        CROSS JOIN v$parameter v
        WHERE u.username = :name AND v.name = 'resource_limit'
        """,
        name=user,
    )
    assert limits == [("1", "TRUE")]


# --- the people


def test_a_person_finishes_what_the_rules_left_open(decided: Bank) -> None:
    ((waiting,),) = decided.query("SELECT id FROM documents WHERE status = 'in_review'")
    finish = "BEGIN back_office.finish(:id, :status); END;"
    with decided.app_login.transaction() as cursor:
        cursor.execute(finish, id=waiting, status="posted")
    assert decided.query("SELECT COUNT(*) FROM documents WHERE status = 'posted'") == [(2,)]
    assert (iban(2),) in decided.query("SELECT payee_iban FROM known_payees")
    assert _refusal(decided.app_login, finish, id=waiting, status="rejected")[0] == 20201


def test_a_person_posts_to_a_payee_that_is_known_already(decided: Bank) -> None:
    decided.send([recent(decided.environment, amount=900)])
    decided.engine().run_once()
    number = max(decided.query("SELECT id FROM documents"))[0]
    with decided.app_login.transaction() as cursor:
        cursor.callproc("back_office.finish", [number, "posted"])
    assert decided.query(f"SELECT status FROM documents WHERE id = {number}") == [("posted",)]
