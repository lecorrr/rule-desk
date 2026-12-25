from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pydantic import ValidationError
from samples import NOON, case, condition_names, iban, ibans, rule, rule_set, tax_ids

from ruledesk.core.deciding import TESTS, Decider, Posted
from ruledesk.core.model import Action, Decision, Facts
from ruledesk.core.search import searchable

LISTS = {"ours": tax_ids("11111111"), "codes": tax_ids("22222222"), "accounts": ibans(1)}


def matches(when: dict[str, Any], facts: Facts | None, posted: Posted, **fields: Any) -> bool:
    decider = Decider(rule_set(rule("it", **when), lists=LISTS))
    return decider.decide(case(facts, **fields), posted).rule_id == "it"


@pytest.mark.parametrize(
    ("when", "inside", "outside"),
    [
        ({"amount": {"over": "100.00"}}, {"amount": 10_001}, {"amount": 10_000}),
        ({"amount": {"at_most": "100.00"}}, {"amount": 10_000}, {"amount": 10_001}),
        (
            {"client": {"in_list": "ours"}},
            {"client_code": "11111111"},
            {"client_code": "11111112"},
        ),
        (
            {"client": {"not_in_list": "ours"}},
            {"client_code": "11111112"},
            {"client_code": "11111111"},
        ),
        ({"payee": {"in_list": "accounts"}}, {"payee_iban": iban(1)}, {"payee_iban": iban(2)}),
        (
            {"payee": {"in_list": "codes"}},
            {"payee_tax_id": "22222222"},
            {"payee_tax_id": "22222223"},
        ),
        ({"payee": {"not_in_list": "accounts"}}, {"payee_iban": iban(2)}, {"payee_iban": iban(1)}),
        (
            {"purpose": {"contains_any": ["оренд", "лізинг"]}},
            {"purpose": "За ЛІЗИНГ авто"},
            {"purpose": "За авто"},
        ),
        (
            {"purpose": {"contains_none": ["оренд", "лізинг"]}},
            {"purpose": "За авто"},
            {"purpose": "Оренда авто"},
        ),
        ({"channel": ["file", "api"]}, {"channel": "api"}, {"channel": "web"}),
        (
            {"time": {"between": "08:00-12:00"}},  # Kyiv, where it is three hours later than UTC
            {"submitted_at": datetime(2026, 10, 14, 5, 0, tzinfo=UTC)},
            {"submitted_at": datetime(2026, 10, 14, 9, 0, tzinfo=UTC)},
        ),
        (
            {"time": {"outside": "08:00-12:00"}},
            {"submitted_at": datetime(2026, 10, 14, 9, 0, tzinfo=UTC)},
            {"submitted_at": datetime(2026, 10, 14, 5, 0, tzinfo=UTC)},
        ),
        (
            {"weekday": ["thu"]},
            {"submitted_at": datetime(2026, 10, 14, 21, 0, tzinfo=UTC)},  # already Thursday in Kyiv
            {"submitted_at": datetime(2026, 10, 14, 20, 59, tzinfo=UTC)},
        ),
    ],
)
def test_a_condition_on_the_document(
    when: dict[str, Any], inside: dict[str, Any], outside: dict[str, Any]
) -> None:
    assert matches(when, None, Posted(), **inside)
    assert not matches(when, None, Posted(), **outside)


DAY, HOUR, SECOND = timedelta(days=1), timedelta(hours=1), timedelta(seconds=1)


@pytest.mark.parametrize(
    ("when", "paid_since", "expected"),
    [
        ({"known_for_days": 30}, NOON - 30 * DAY, True),
        ({"known_for_days": 30}, NOON - 30 * DAY + SECOND, False),
        ({"known_for_days": 30}, None, False),
        ({"newer_than_days": 30}, NOON - 30 * DAY, False),
        ({"newer_than_days": 30}, NOON - 30 * DAY + SECOND, True),
        ({"newer_than_days": 30}, None, True),
    ],
)
def test_how_long_the_payee_is_known(
    when: dict[str, Any], paid_since: datetime | None, expected: bool
) -> None:
    assert matches({"payee": when}, Facts(payee_paid_since=paid_since), Posted()) is expected


@pytest.mark.parametrize(
    ("before", "expected"),
    [(NOON - 24 * HOUR, True), (NOON - 24 * HOUR - SECOND, False), (None, False)],
)
def test_the_same_payment_again(before: datetime | None, expected: bool) -> None:
    facts = Facts(same_payment_at=before)
    assert matches({"repeated": {"within_hours": 24}}, facts, Posted()) is expected


@pytest.mark.parametrize(
    ("when", "posted", "expected"),
    [
        ({"total_over": "1 000.00"}, Posted(40_000, 1), False),  # 400 + this one's 600
        ({"total_over": "1 000.00"}, Posted(40_001, 1), True),
        ({"total_at_most": "1 000.00"}, Posted(40_000, 1), True),
        ({"total_at_most": "1 000.00"}, Posted(40_001, 1), False),
        ({"count_over": 2}, Posted(0, 1), False),
        ({"count_over": 2}, Posted(0, 2), True),
        ({"count_at_most": 2}, Posted(0, 1), True),
        ({"count_at_most": 2}, Posted(0, 2), False),
    ],
)
def test_the_day_so_far_includes_this_document(
    when: dict[str, Any], posted: Posted, expected: bool
) -> None:
    assert matches({"today": when}, None, posted, amount=60_000) is expected


def test_the_day_adds_up() -> None:
    assert Posted().plus(60_000).plus(1) == Posted(total=60_001, count=2)


def test_the_tables_above_leave_no_condition_out() -> None:
    assert set(TESTS) == condition_names()


def test_the_first_rule_that_matches_decides() -> None:
    rules = rule_set(
        rule("too-large", "review", amount={"over": "5 000.00"}),
        rule("rent", "post", purpose={"contains_any": ["оренд"]}),
        rule("everything-small", "reject", amount={"at_most": "10 000.00"}),
    )
    decide = Decider(rules).decide
    assert decide(case(amount=500_001), Posted()) == Decision(Action.REVIEW, "too-large")
    assert decide(case(amount=500_000), Posted()) == Decision(Action.POST, "rent")
    assert decide(case(purpose="інше"), Posted()) == Decision(Action.REJECT, "everything-small")


def test_all_conditions_of_a_rule_have_to_hold() -> None:
    decide = Decider(rule_set(rule("both", amount={"at_most": "100.00"}, channel=["web"]))).decide
    assert decide(case(amount=10_000), Posted()).rule_id == "both"
    assert decide(case(amount=10_001), Posted()).rule_id == "default"
    assert decide(case(amount=10_000, channel="api"), Posted()).rule_id == "default"


@pytest.mark.parametrize(
    ("term", "purpose", "expected"),
    [
        ("заробітн плат", "Виплата заробітної плати за жовтень", True),
        ("заробітн плат", "Плата заробітна", False),  # the words follow each other in this order
        ("плат", "Сплата податку", False),  # a term is the beginning of a word
        ("обов'язков", "Обов’язковий платіж", True),
        ("оренд", "ОРЕНДА,офіс", True),
        ("кредит", "Погашення kpeдиту", True),  # with a Latin k, p and e
        ("invoice", "Payment by INVOICE 15", True),
        ("пдв", "у т.ч. ПДВ 20%", True),
        ("1.25", "1725", False),  # a dot is a dot
        # what nobody sees divides no word, and is no letter of one
        ("крипт", "За кр\u200bипто", True),  # a space without width
        ("крипт", "За кр\u00adипто", True),  # a soft hyphen, as text processors leave them
        ("крипт", "За кри\u0301пто", True),  # a stress mark
        ("крипт", "За кр\u3164ипто", True),  # a letter that is blank
        ("крипт", "За кр\x08ипто", True),
        ("йод", "За и\u200b\u0306од", True),  # й in two parts, held apart
        ("крипт", "За кр\u2028ипто", False),  # a new line is seen
    ],
)
def test_terms_are_found_the_way_people_type(term: str, purpose: str, expected: bool) -> None:
    assert (
        matches({"purpose": {"contains_any": [term]}}, None, Posted(), purpose=purpose) is expected
    )


@pytest.mark.parametrize("term", ["---", "«…»", "а-б", "№"])
def test_a_term_says_what_to_look_for(term: str) -> None:
    """One without letters would be found in every purpose, and its rule would post everything."""
    with pytest.raises(ValidationError, match="щонайменше 3 літери або цифри"):
        rule_set(rule("dash", purpose={"contains_any": [term]}))


def test_searchable_text_has_nothing_but_words() -> None:
    assert searchable("  №15 — «Оплата»;\tза\nоренду ") == "no15 оплата за оренду".translate(
        str.maketrans("no", "nо")  # the Latin o of the folded № reads as a Cyrillic one
    )
