from typing import Any

from changes import CHECK, FAILED, NEW, OLD, change, impact
from hypothesis import given
from pydantic import TypeAdapter
from samples import (
    CONDITIONS,
    case,
    condition_names,
    ibans,
    rule,
    rule_set,
    tax_ids,
)

from ruledesk.core import messages
from ruledesk.core.change import Stage
from ruledesk.core.deciding import Decider, Posted
from ruledesk.core.lint import Ceiling
from ruledesk.core.model import money
from ruledesk.core.reading import Problem
from ruledesk.core.replay import PastDecision, compare
from ruledesk.core.text import Blocks, Bullets, Table


def text_of(blocks: Blocks | None) -> str:
    """All the text in blocks, on one line."""
    assert blocks is not None
    return str(TypeAdapter(Blocks).dump_json(blocks).decode()).replace("\u00a0", " ")


def test_every_condition_has_words() -> None:
    assert set(messages.PHRASES) == condition_names()


@given(CONDITIONS)
def test_a_rule_says_each_of_its_conditions(when: dict[str, Any]) -> None:
    lists = {name: tax_ids() for name in "abcd"} | {name: ibans() for name in "ef"}
    rules = rule_set(rule("it", **when), lists=lists)
    text = messages.describe_rule(rules.rules[0], dict.fromkeys(lists, "Назва"))
    parts = sum(len(v) if isinstance(v, dict) else 1 for v in when.values())
    assert len(text.split("; ")) == parts


def test_a_report_shows_what_changes() -> None:
    text = text_of(messages.check_report(CHECK))
    assert "Інакше вирішиться 4 із 6 документів (66.67%)" in text
    assert '"1 000.00 грн","5 000.00 грн"' in text  # the largest payment without a person
    assert "передати людині (жодне правило)" in text
    assert "14 000.00 грн" in text  # 2 + 3 + 4 + 5 thousand
    assert "межу перевищено" in text
    assert "Прогноз зроблено 14.10.2026 12:00 на 6 документах за 30 дн." in text
    assert "Проводиться без людини, за 30 дн." in text
    assert "rules.yaml:4: правило зайве" in text


def test_the_facts_compare_today_with_the_time_after_the_change() -> None:
    caps = {"before": Ceiling(100_000, 300_000), "after": Ceiling(None, 900_000)}
    assert messages.facts(impact().model_copy(update=caps), 30) == [
        ("Проводиться без людини, за 30 дн.", "16.67% (1)", "83.33% (5)"),
        ("На суму", money(100_000), money(1_500_000)),
        ("Найбільший платіж без людини", money(100_000), "без межі"),
        ("Найбільше на клієнта за день", money(300_000), money(900_000)),
    ]


def test_a_report_names_the_largest_documents_that_change() -> None:
    tables = [block for block in messages.check_report(CHECK) if isinstance(block, Table)]
    human, automatic = "передати людині (жодне правило)", "провести без людини (small)"
    assert tables[1].rows == ((human, automatic, "4", money(1_400_000)),)
    assert tables[2].rows == tuple(
        (str(number), "UA…0001", money(number * 100_000), human, automatic)
        for number in (5, 4, 3, 2)
    )


def test_a_failed_check_shows_the_mistakes_and_nothing_else() -> None:
    assert messages.headline(FAILED) == "Помилок: 1"
    assert "rules.yaml:3: не так" in text_of(messages.check_report(FAILED))


def test_a_list_of_mistakes_stays_readable_whatever_went_wrong() -> None:
    many = tuple(Problem("rules.yaml", line, "не так" * 100) for line in range(1, 41))
    (_, listed) = messages.check_report(FAILED.updated(problems=many))
    assert isinstance(listed, Bullets)
    assert len(listed.items) == 26
    assert listed.items[-1] == "і ще 15"
    assert max(len(str(item)) for item in listed.items) == 401
    (_, listed) = messages.check_report(FAILED.updated(problems=many[:25]))
    assert isinstance(listed, Bullets)
    assert len(listed.items) == 25, "nothing is left out"


def test_a_forecast_that_cannot_be_made_says_which_documents_are_to_blame() -> None:
    wrong = Decider(NEW).decide(case(id=5, amount=200_000), Posted())
    past = [PastDecision(case(id=5, amount=200_000), wrong, 1)]
    comparison = compare(past, {1: Decider(OLD)}, Decider(OLD))
    text = messages.unproven(comparison)
    assert "1 документ." in text
    assert "документ 5: рушій вирішив провести без людини (small), а повтор дає" in text


def test_the_approval_build_names_people() -> None:
    assert not messages.is_approved(change(Stage.APPROVAL, release=None))
    assert messages.approval_line(change(Stage.APPROVAL, release=None)) == "Чекає: чогось"
    for stage in (Stage.APPROVED, Stage.DONE):
        assert messages.is_approved(change(stage, release=None))
    assert messages.approval_line(change(Stage.TEST)) == "Погодили: o.koval (інженер)"


def test_a_check_without_new_rules_says_so() -> None:
    same = CHECK.model_copy(update={"digest": OLD.digest, "impact": None, "why_high": ()})
    assert text_of(messages.check_report(same)).count("не змінюються") == 1
