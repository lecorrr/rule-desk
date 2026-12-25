"""What the bank's database refuses, whatever the programs do."""

from __future__ import annotations

from datetime import datetime

import pytest
from bank import Bank
from catalog import departures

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
