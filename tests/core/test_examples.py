from typing import Any

import pytest
from samples import iban, ibans, rule, rule_set, tax_ids

from ruledesk.core.examples import failed_cases, read_cases
from ruledesk.core.model import RuleSet
from ruledesk.core.reading import Files, Problem, UnreadableError

CASES = f"""\
cases:
  - title: Мала сума проходить
    document: &no
      client: "11111111"
      payee_iban: {iban(1)}
      payee_tax_id: "22222222"
      amount: 1 000.00
      purpose: Оплата за папір
      submitted: 2026-10-14 11:20
    expect: {{action: post, rule: small}}

  - title: Друга за день уже ні
    document:
      client: "11111111"
      payee_iban: {iban(1)}
      payee_tax_id: "22222222"
      amount: 100.00
      purpose: Оплата за папір
      submitted: 2026-10-14 11:20
    known: {{posted_today: 950.00, posted_today_count: 1}}
    expect: {{action: review}}
""".replace(" &no", "")

RULES = rule_set(rule("small", today={"total_at_most": "1 000.00"}))


def wrong(files: Files, rules: RuleSet) -> list[Problem]:
    return failed_cases(files, read_cases(files), rules)


def test_agreed_cases_pass() -> None:
    assert wrong({"cases.yaml": CASES}, RULES) == []


def test_a_case_that_goes_another_way_is_named_with_its_line() -> None:
    failed = wrong({"cases.yaml": CASES.replace("950.00", "900.00")}, RULES)
    assert [str(problem) for problem in failed] == [
        "cases.yaml:12: «Друга за день уже ні»: домовлено review, а виходить post (small)"
    ]


def test_the_rule_counts_when_the_case_names_one() -> None:
    renamed = rule_set(rule("tiny", today={"total_at_most": "1 000.00"}))
    (failed,) = wrong({"cases.yaml": CASES}, renamed)
    assert failed.text.endswith("домовлено post (small), а виходить post (tiny)")


EVERYTHING = f"""\
cases:
  - title: Усе, що може бути в прикладі
    document:
      client: "11111111"
      payee_iban: {iban(1)}
      payee_tax_id: "22222222"
      amount: 100.00
      purpose: Оплата за папір
      channel: file
      submitted: 2026-10-14 01:20
    known:
      payee_paid_days_ago: 30
      same_payment_hours_ago: 5
      posted_today: 950.00
      posted_today_count: 2
    expect: {{action: post}}
"""
LISTS = {"clients": tax_ids("11111111"), "accounts": ibans(1), "payees": tax_ids("22222222")}


@pytest.mark.parametrize(
    ("met", "not_met"),
    [
        ({"client": {"in_list": "clients"}}, {"client": {"not_in_list": "clients"}}),
        ({"payee": {"in_list": "accounts"}}, {"payee": {"not_in_list": "accounts"}}),
        ({"payee": {"in_list": "payees"}}, {"payee": {"not_in_list": "payees"}}),
        ({"amount": {"at_most": "100.00"}}, {"amount": {"over": "100.00"}}),
        ({"purpose": {"contains_any": ["папір"]}}, {"purpose": {"contains_none": ["папір"]}}),
        ({"channel": ["file"]}, {"channel": ["web", "api"]}),
        ({"time": {"between": "01:20-01:21"}}, {"time": {"outside": "01:20-01:21"}}),
        ({"weekday": ["wed"]}, {"weekday": ["tue"]}),  # in Kyiv, by UTC it is still Tuesday
        ({"payee": {"known_for_days": 30}}, {"payee": {"known_for_days": 31}}),
        ({"repeated": {"within_hours": 5}}, {"repeated": {"within_hours": 4}}),
        ({"today": {"total_at_most": "1 050.00"}}, {"today": {"total_over": "1 050.00"}}),
        ({"today": {"count_over": 2}}, {"today": {"count_at_most": 2}}),
    ],
)
def test_everything_in_a_case_reaches_the_rules(
    met: dict[str, Any], not_met: dict[str, Any]
) -> None:
    files = {"cases.yaml": EVERYTHING}
    assert wrong(files, rule_set(rule("it", **met), lists=LISTS)) == []
    assert len(wrong(files, rule_set(rule("it", **not_met), lists=LISTS))) == 1


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        (iban(1), iban(1)[:-1] + "0", "cases.yaml:5: cases.1.document.payee_iban: це не IBAN"),
        ('client: "11111111"', "client: 111", "cases.1.document.client: код має 8 або 10 цифр"),
        ("2026-10-14 11:20", "14.10.2026", "cases.1.document.submitted: час пишіть так"),
        ("cases:", "case:", "cases: бракує цього ключа"),
    ],
)
def test_a_mistake_in_a_case_is_named(old: str, new: str, message: str) -> None:
    with pytest.raises(UnreadableError) as caught:
        read_cases({"cases.yaml": CASES.replace(old, new)})
    assert message in str(caught.value)
