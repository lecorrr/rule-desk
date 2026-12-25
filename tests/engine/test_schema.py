"""What the bank's database refuses, whatever the programs do."""

from __future__ import annotations

from datetime import datetime

import pytest
from bank import Bank
from catalog import departures
from samples import rule, rule_set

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


def test_the_adapter_refuses_what_the_driver_would_get_wrong(bank: Bank) -> None:
    with bank.admin.transaction() as cursor:
        with pytest.raises(ValueError, match="has no time zone"):
            cursor.execute("SELECT :moment FROM dual", moment=datetime(2026, 10, 14))  # noqa: DTZ001
        with pytest.raises(TypeError, match="read NOW with SYS_EXTRACT_UTC"):
            cursor.execute("SELECT SYSTIMESTAMP AS now FROM dual")


# --- constraints and rights


def test_the_tables_keep_to_the_conventions(bank: Bank) -> None:
    assert departures(bank.admin, "BANK") == []


@pytest.mark.parametrize("user", ["ENGINE", "DESK"])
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
