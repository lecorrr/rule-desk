"""What the command line answers: how things stand, and why a document was decided as it was."""

from __future__ import annotations

from changes import new
from hypothesis import given
from samples import CASES, NOON, POSTED, RULE_SETS, case, rule, rule_set

from ruledesk.adapters.terminal import plain
from ruledesk.core.answers import drift, explain, in_force, trace, under_way
from ruledesk.core.change import Stage
from ruledesk.core.deciding import Case, Decider, Posted
from ruledesk.core.flow import InForce
from ruledesk.core.model import DEFAULT_RULE_ID, Decision, RuleSet
from ruledesk.core.replay import PastDecision

RULES = rule_set(
    rule("staff", client={"in_list": "staff"}),
    rule("small", amount={"at_most": "1 000.00"}, today={"count_at_most": 2}),
    rule("night", action="reject", time={"between": "00:00-06:00"}),
    lists={"staff": {"title": "Свої", "kind": "tax_id", "entries": ["11111112"]}},
)


@given(rules=RULE_SETS, found=CASES, posted=POSTED)
def test_the_explanation_ends_at_the_decision(rules: RuleSet, found: Case, posted: Posted) -> None:
    """The explanation tests the same conditions as the engine, so it ends at the same rule."""
    decision = Decider(rules).decide(found, posted)
    *before, last = trace(rules, found, posted)
    assert not any(traced.matches for traced in before)
    if last.matches:
        assert decision == Decision(last.rule.action, last.rule.id)
    else:
        assert decision == Decision(rules.default.action, DEFAULT_RULE_ID)
        assert len(before) + 1 == len(rules.rules)


def test_one_document_explained() -> None:
    found = case(amount=60_000)
    posted = Posted(total=150_000, count=2)
    past = PastDecision(found, Decider(RULES).decide(found, posted), switch=1)
    text = plain(explain(past, posted, RULES, "реліз №7")).replace("\u00a0", " ")
    assert "Клієнт 11111111, 600.00 грн, вебкабінет, подано 14.10.2026 12:00" in text
    assert "Того дня до нього без людини: 2, разом 1 500.00 грн" in text
    assert "передати людині: «Дивиться людина»" in text
    assert f"Правила: реліз №7, відбиток {RULES.digest[:12]}" in text
    assert "Правило staff (staff): ні\n  - ні: клієнт зі списку «Свої»" in text
    assert (
        "Правило small (small): ні\n  - так: сума до 1 000.00 грн включно\n"
        "  - ні: за день разом із цим без людини не більше 2 платежів"
    ) in text
    assert text.endswith("Дивиться людина: решта, передати людині")
    assert "УВАГА" not in text


def test_the_rule_that_decided_is_the_last_one() -> None:
    found = case(amount=60_000)
    past = PastDecision(found, Decider(RULES).decide(found, Posted()), switch=1)
    text = plain(explain(past, Posted(), RULES, "реліз №7"))
    assert "\nпровести без людини: «Правило small»\n" in text
    assert "Правило small (small): так, провести без людини" in text
    assert "night" not in text
    assert "решта" not in text


def test_a_decision_that_cannot_be_repeated_gets_a_warning() -> None:
    past = PastDecision(
        case(amount=60_000), Decision(RULES.default.action, DEFAULT_RULE_ID), switch=1
    )
    text = plain(explain(past, Posted(), RULES, "реліз №7"))
    assert "УВАГА: повтор вирішує інакше: провести без людини (small)" in text


def test_how_things_stand() -> None:
    now = InForce(4, RULES.digest, "older", 12, None, "Підняти ліміт", NOON)
    change = new(stage=Stage.SCHEDULED, waiting_for=("вікна для змін у проді, 15.10.2026 10:00",))
    text = plain((*in_force({"прод": now, "тест": None}), *under_way([change])))
    assert f"прод  реліз №12     {RULES.digest[:12]}  14.10.2026 12:00  Підняти ліміт" in text
    assert "тест  немає правил" in text
    assert "№7           RULE-7" in text
    assert "випробувано на тесті, чекає: вікна для змін у проді, 15.10.2026 10:00" in text
    assert plain(under_way([])).endswith("Немає.")


def test_a_warning_about_drift_names_the_command_that_ends_it() -> None:
    now = InForce(4, RULES.digest, "older", 99, None, "вручну", NOON)
    text = plain((drift(now),))
    assert "перемикання №4 у проді зроблено в обхід деску" in text
    assert "повертає `rule-desk rollback`" in text
