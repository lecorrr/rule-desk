from typing import Any

import pytest
from hypothesis import given
from samples import CASES, POSTED, RULE_SETS, condition_names, rule, rule_set, tax_ids

from ruledesk.core.deciding import Case, Decider, Posted
from ruledesk.core.lint import FOLLOWS, DeadRule, dead_rules
from ruledesk.core.model import RuleSet

LISTS = {
    "small": tax_ids("22222221"),
    "large": tax_ids("22222221", "22222222"),
    "other": tax_ids("33333333"),
    "empty": tax_ids(),
}


@given(RULE_SETS, CASES, POSTED)
def test_a_dead_rule_never_decides(rules: RuleSet, case: Case, posted: Posted) -> None:
    decision = Decider(rules).decide(case, posted)
    assert decision.rule_id not in {rule.rule_id for rule in dead_rules(rules)}


def test_the_lint_knows_every_condition() -> None:
    assert set(FOLLOWS) == condition_names()


WIDE_AND_NARROW: list[tuple[dict[str, Any], dict[str, Any]]] = [
    ({"amount": {"over": "100.00"}}, {"amount": {"over": "100.01"}}),
    ({"amount": {"at_most": "100.00"}}, {"today": {"total_at_most": "50.00"}}),
    ({"amount": {"at_most": "100.00"}}, {"today": {"total_at_most": "100.00"}}),
    ({"client": {"in_list": "large"}}, {"client": {"in_list": "small"}}),
    ({"client": {"in_list": "large"}}, {"client": {"in_list": "large"}, "channel": ["web"]}),
    ({"client": {"not_in_list": "small"}}, {"client": {"not_in_list": "large"}}),
    ({"payee": {"in_list": "large"}}, {"payee": {"in_list": "small"}}),
    ({"payee": {"not_in_list": "small"}}, {"payee": {"not_in_list": "large"}}),
    ({"payee": {"not_in_list": "small"}}, {"payee": {"in_list": "other"}}),
    (
        {"payee": {"not_in_list": "small"}},
        {"payee": {"not_in_list": "small"}, "weekday": ["mon"]},
    ),
    ({"payee": {"known_for_days": 10}}, {"payee": {"known_for_days": 30}}),
    ({"payee": {"newer_than_days": 30}}, {"payee": {"newer_than_days": 10}}),
    (
        {"purpose": {"contains_any": ["плат", "оренд"]}},
        {"purpose": {"contains_any": ["заробітна плата"]}},
    ),
    (
        {"purpose": {"contains_any": ["заробітн плат"]}},
        {"purpose": {"contains_any": ["виплата заробітної плати"]}},
    ),
    (
        {"purpose": {"contains_none": ["кредит дог"]}},
        {"purpose": {"contains_none": ["кредит"]}},
    ),
    ({"channel": ["web", "api"]}, {"channel": ["api"]}),
    ({"channel": ["web", "api", "file"]}, {"amount": {"over": "1.00"}}),
    ({"time": {"between": "08:00-20:00"}}, {"time": {"between": "09:00-20:00"}}),
    ({"time": {"outside": "09:00-10:00"}}, {"time": {"outside": "08:00-20:00"}}),
    ({"time": {"outside": "09:00-10:00"}}, {"time": {"between": "10:00-11:00"}}),
    ({"weekday": ["mon", "tue"]}, {"weekday": ["mon"]}),
    ({"today": {"total_over": "100.00"}}, {"amount": {"over": "100.00"}}),
    ({"today": {"total_at_most": "100.00"}}, {"today": {"total_at_most": "50.00"}}),
    ({"today": {"count_over": 0}}, {"channel": ["web"]}),
    ({"today": {"count_over": 2}}, {"today": {"count_over": 3}}),
    ({"today": {"count_at_most": 3}}, {"today": {"count_at_most": 2}}),
    ({"repeated": {"within_hours": 24}}, {"repeated": {"within_hours": 1}}),
]


@pytest.mark.parametrize(("wide", "narrow"), WIDE_AND_NARROW)
def test_a_wide_rule_hides_a_narrow_one_behind_it(
    wide: dict[str, Any], narrow: dict[str, Any]
) -> None:
    rules = rule_set(rule("wide", "post", **wide), rule("narrow", "reject", **narrow), lists=LISTS)
    assert dead_rules(rules) == [DeadRule("narrow", "wide", changes_action=True)]


@pytest.mark.parametrize(("wide", "narrow"), WIDE_AND_NARROW)
def test_a_narrow_rule_before_a_wide_one_hides_nothing(
    wide: dict[str, Any], narrow: dict[str, Any]
) -> None:
    rules = rule_set(rule("narrow", "post", **narrow), rule("wide", "reject", **wide), lists=LISTS)
    assert dead_rules(rules) == []


def test_the_second_of_two_equal_rules_is_dead() -> None:
    twice: dict[str, Any] = {"amount": {"over": "100.00"}, "client": {"in_list": "small"}}
    rules = rule_set(rule("first", **twice), rule("second", **twice), lists=LISTS)
    assert dead_rules(rules) == [DeadRule("second", "first", changes_action=False)]


def test_a_hidden_rule_may_have_the_same_action() -> None:
    rules = rule_set(
        rule("all", "post", amount={"at_most": "500.00"}),
        rule("some", "post", amount={"at_most": "100.00"}),
    )
    assert dead_rules(rules) == [DeadRule("some", "all", changes_action=False)]


@pytest.mark.parametrize(
    "when",
    [
        {"payee": {"known_for_days": 30, "newer_than_days": 30}},
        {"amount": {"over": "500.00"}, "today": {"total_at_most": "500.00"}},
        {"today": {"total_over": "5.00", "total_at_most": "5.00"}},
        {"today": {"count_over": 3, "count_at_most": 3}},
        {"client": {"in_list": "empty"}},
        {"payee": {"in_list": "small", "not_in_list": "large"}},
        {"purpose": {"contains_any": ["кредитн лін"], "contains_none": ["кредит"]}},
    ],
)
def test_a_rule_that_contradicts_itself_is_dead(when: dict[str, Any]) -> None:
    rules = rule_set(rule("never", **when), lists=LISTS)
    assert dead_rules(rules) == [DeadRule("never", None, changes_action=True)]


def test_a_dead_rule_hides_nothing_itself() -> None:
    rules = rule_set(
        rule("never", "reject", payee={"in_list": "empty"}),
        rule("alive", "post", payee={"in_list": "empty", "known_for_days": 1}),
        lists=LISTS,
    )
    assert [dead.taken_by for dead in dead_rules(rules)] == [None, None]
