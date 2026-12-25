"""What people type into the files, and what it becomes."""

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic_core import PydanticCustomError
from samples import RULE_SETS, iban

from ruledesk.core.model import (
    RuleSet,
    digest_of,
    hryvnias,
    is_iban,
    is_tax_id,
    money,
    parse_hours,
    parse_hryvnias,
    read_content,
)

MOST = 10**15 - 1


@pytest.mark.parametrize(
    ("text", "kopiykas"),
    [
        ("0.01", 1),
        ("1", 100),
        ("1.5", 150),
        ("1.05", 105),
        (" 1 000.50 ", 100_050),
        ("1_000", 100_000),
        ("1\u00a0000", 100_000),
        ("1000000", 100_000_000),
        ("9 999 999 999 999.99", MOST),
    ],
)
def test_an_amount_is_read_to_the_kopiyka(text: str, kopiykas: int) -> None:
    assert parse_hryvnias(text) == kopiykas


@pytest.mark.parametrize(
    "text",
    ["0", "0.00", "10 000 000 000 000.00", "-1", "1,50", "1.005", "1.", ".5", "1 00", "1 0000", ""],
)
def test_what_is_no_amount_is_refused(text: str) -> None:
    with pytest.raises(PydanticCustomError, match=r"не схоже на суму|поза межами"):
        parse_hryvnias(text)


@given(st.integers(1, MOST))
def test_an_amount_comes_back_as_it_was_written(kopiykas: int) -> None:
    assert parse_hryvnias(hryvnias(kopiykas)) == kopiykas
    assert parse_hryvnias(money(kopiykas).removesuffix("\u00a0грн")) == kopiykas


def test_hours_are_read_to_the_minute() -> None:
    hours = parse_hours(" 08:05 - 17:45 ")
    assert (hours.start.hour, hours.start.minute) == (8, 5)
    assert (hours.end.hour, hours.end.minute) == (17, 45)
    assert parse_hours(str(hours)) == hours


@pytest.mark.parametrize("text", ["08:05-08:05", "17:45-08:05", "8:05-17:45", "08:60-09:00", "24"])
def test_what_is_no_part_of_a_day_is_refused(text: str) -> None:
    with pytest.raises(PydanticCustomError, match=r"не схоже на проміжок|має починатися раніше"):
        parse_hours(text)


REGISTRY_EXAMPLE = "UA213223130000026007233566001"
"""The example for Ukraine in the IBAN registry of SWIFT."""


@pytest.mark.parametrize(
    ("text", "is_one"),
    [
        (REGISTRY_EXAMPLE, True),
        (iban(12_345), True),
        (REGISTRY_EXAMPLE[:-1], False),
        (REGISTRY_EXAMPLE + "0", False),
        (REGISTRY_EXAMPLE.replace("UA", "PL"), False),
        (REGISTRY_EXAMPLE.replace("UA", "ua"), False),
        (f"{REGISTRY_EXAMPLE}\n", False),
    ],
)
def test_an_iban_is_recognised(text: str, is_one: bool) -> None:
    assert is_iban(text) is is_one


@given(st.integers(2, 28), st.integers(1, 9))
def test_no_wrong_digit_of_an_iban_gets_through(place: int, by: int) -> None:
    wrong = str((int(REGISTRY_EXAMPLE[place]) + by) % 10)
    assert not is_iban(REGISTRY_EXAMPLE[:place] + wrong + REGISTRY_EXAMPLE[place + 1 :])


@pytest.mark.parametrize(
    ("text", "is_one"),
    [("12345678", True), ("1234567890", True), ("123456789", False), ("1234567a", False)],
)
def test_the_code_of_a_company_or_a_person_is_recognised(text: str, is_one: bool) -> None:
    assert is_tax_id(text) is is_one


@given(RULE_SETS)
def test_stored_content_is_the_same_rule_set(rules: RuleSet) -> None:
    assert digest_of(rules.content) == rules.digest
    assert read_content(rules.content, rules.digest) == rules
    with pytest.raises(ValueError, match="does not have that digest"):
        read_content(f"{rules.content} ", rules.digest)
