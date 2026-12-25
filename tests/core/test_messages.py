import re
from dataclasses import replace
from typing import Any

import pytest
from changes import CHECK, FAILED, NEW, OLD, change, impact, new
from hypothesis import given
from pydantic import TypeAdapter
from samples import (
    CONDITIONS,
    NOON,
    case,
    condition_names,
    iban,
    ibans,
    rule,
    rule_set,
    tax_ids,
)

from ruledesk.core import messages
from ruledesk.core.change import Stage
from ruledesk.core.deciding import Decider, Posted
from ruledesk.core.flow import InForce
from ruledesk.core.lint import Ceiling
from ruledesk.core.model import money
from ruledesk.core.reading import Problem
from ruledesk.core.replay import PastDecision, compare
from ruledesk.core.text import Block, Blocks, Bullets, Heading, Line, Link, Table, paragraph

LINKS = messages.Links("https://git/7", "https://jira/RULE-7", "https://wiki/7")


def text_of(blocks: Blocks | None) -> str:
    """All the text in blocks, on one line."""
    assert blocks is not None
    return str(TypeAdapter(Blocks).dump_json(blocks).decode()).replace("\u00a0", " ")


def table_of(block: Block) -> dict[Line, Line]:
    """A table with two columns."""
    assert isinstance(block, Table)
    return {name: value for name, value in block.rows}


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


def test_only_a_change_on_its_way_waits_for_something() -> None:
    assert messages.status_line(change(Stage.TEST)) == "на тесті, чекає: чогось"
    assert messages.status_line(change(Stage.DONE)) == "завершено: чогось"
    assert messages.status_line(change(Stage.TEST, waiting_for=())) == "на тесті"


def test_a_check_without_new_rules_says_so() -> None:
    same = CHECK.model_copy(update={"digest": OLD.digest, "impact": None, "why_high": ()})
    assert text_of(messages.check_report(same)).count("не змінюються") == 1


def test_the_comment_says_how_the_check_went_and_where_the_rest_is() -> None:
    passed = messages.pull_request_comment(change(Stage.APPROVAL), CHECK, LINKS)
    assert passed[:2] == (
        Heading(text="Правила пройшли перевірку"),
        paragraph("Стан: на погодженні, чекає: чогось."),
    )
    issue, page = (
        Link(text="Задача", url="https://jira/RULE-7"),
        Link(text="Сторінка зміни", url="https://wiki/7"),
    )
    assert passed[-1] == Bullets(items=(issue, page))
    nowhere = messages.Links("https://git/7")
    failed = messages.pull_request_comment(change(Stage.CHECKING), FAILED, nowhere)
    assert failed[0] == Heading(text="Перевірка знайшла помилки")
    assert failed[-1] == Bullets(items=("rules.yaml:3: не так",)), "no links after it"


def test_an_incident_names_the_release_and_the_reason() -> None:
    title, blocks = messages.incident(change(Stage.ROLLED_BACK, waiting_for=("причина",)), LINKS)
    assert title == "Правила релізу №12 повернуто назад (RULE-7)"
    assert Bullets(items=("причина",)) in blocks
    pull_request = Link(text="Пул-реквест", url="https://git/7")
    assert blocks[-1] == Bullets(
        items=(pull_request, Link(text="Сторінка зміни", url="https://wiki/7"))
    )


def test_the_page_of_a_change_has_all_of_it() -> None:
    title, blocks = messages.change_page(change(Stage.WATCH), LINKS)
    assert title == "Зміна правил, пул-реквест №7"
    assert table_of(blocks[0]) == {
        "Задача": "RULE-7",
        "Що змінюється": "RULE-7 Підняти ліміт",
        "Стан": "у проді, під наглядом, чекає: чогось",
        "Автор": "i.bondar",
        "На обліку з": "14.10.2026 12:00",
        "Погодили": "o.koval (інженер)",
        "Реліз": f"№12, правила {NEW.digest[:12]}",
        "На тесті з": "14.10.2026 12:00, перемикання №14",
        "У проді з": "14.10.2026 12:00, перемикання №14",
    }
    assert blocks[2] == Heading(text="Перевірка")
    assert blocks[3:] == messages.check_report(CHECK)


def test_the_page_of_a_new_change_is_short() -> None:
    _, blocks = messages.change_page(new(issue=None), messages.Links("https://git/7"))
    known = table_of(blocks[0])
    assert (known["Задача"], known["Погодили"]) == ("немає", "ще ніхто")
    assert not known.keys() & {"Реліз", "На тесті з", "У проді з"}
    assert blocks[1:] == (Bullets(items=(Link(text="Пул-реквест", url="https://git/7"),)),)


def test_the_journal_has_a_line_for_every_change() -> None:
    (table,) = messages.journal_page(
        [
            (change(Stage.DONE), LINKS),
            (change(Stage.ABORTED, issue=None, release=None), messages.Links("https://git/7")),
        ]
    )
    assert isinstance(table, Table)
    title = Link(text="RULE-7 Підняти ліміт", url="https://git/7")
    rest = ("o.koval (інженер)", "14.10.2026 12:00")
    assert table.rows == (
        ("12", Link(text="RULE-7", url="https://jira/RULE-7"), title, *rest, "завершено: чогось"),
        ("?", "без задачі", title, *rest, "зупинено: чогось"),
    )


@pytest.mark.parametrize("stage", list(Stage))
def test_no_text_about_a_change_has_a_whole_account_number(stage: Stage) -> None:
    now = change(stage)
    texts = [
        text_of(messages.pull_request_comment(now, CHECK, LINKS)),
        text_of(messages.issue_comment(None, now, LINKS) or ()),
        text_of(messages.incident(now, LINKS)[1]),
        text_of(messages.change_page(now, LINKS)[1]),
        text_of(messages.journal_page([(now, LINKS)])),
    ]
    assert "UA…0001" in texts[0]
    for text in texts:
        assert iban(1) not in text
        assert not re.search(r"\d{12}", text.replace(" ", ""))


@pytest.mark.parametrize(
    ("before", "after", "expected"),
    [
        (Stage.CHECKING, Stage.APPROVAL, "Чекає: чогось"),
        (Stage.APPROVAL, Stage.APPROVED, "o.koval (інженер)"),
        (Stage.APPROVED, Stage.TEST, "Реліз №12 іде на тест"),
        (Stage.TEST, Stage.SCHEDULED, "Далі чекає: чогось"),
        (Stage.SCHEDULED, Stage.WATCH, "діє в проді з 14.10.2026 12:00"),
        (Stage.WATCH, Stage.DONE, "Завершено: чогось"),
        (Stage.WATCH, Stage.ROLLED_BACK, "попередні правила. Причина: чогось"),
        (Stage.TEST, Stage.ABORTED, "Зупинено: чогось"),
        (Stage.APPROVAL, Stage.DECLINED, "Відхилено: чогось"),
        (Stage.APPROVAL, Stage.CHECKING, None),
    ],
)
def test_the_issue_gets_a_comment_about_each_stage(
    before: Stage, after: Stage, expected: str | None
) -> None:
    comment = messages.issue_comment(change(before), change(after), LINKS)
    if expected is None:
        assert comment is None
    else:
        assert expected in text_of(comment)
        assert "https://git/7" in text_of(comment)


def test_the_issue_gets_no_comment_twice() -> None:
    now = change(Stage.WATCH)
    later = now.model_copy(update={"waiting_for": ("іншого",)})
    assert messages.issue_comment(now, later, LINKS) is None


IN_FORCE = InForce(4, NEW.digest, "older", 12, None, "RULE-7", NOON)


@pytest.mark.parametrize(
    ("release", "rolled_back", "expected"),
    [
        (12, None, "реліз №12"),
        (None, 12, "після повернення релізу №12"),
        (None, None, "перші правила"),
    ],
)
def test_where_the_rules_in_force_come_from(
    release: int | None, rolled_back: int | None, expected: str
) -> None:
    now = replace(IN_FORCE, release=release, rolled_back=rolled_back)
    assert messages.origin(now) == expected


def test_the_rules_page_has_every_rule_in_order() -> None:
    rules = rule_set(
        rule("budget", payee={"in_list": "treasury"}) | {"note": "Штрафи за затримку"},
        rule("own", client={"in_list": "treasury"}, payee={"in_list": "accounts"}),
        rule("rest", "reject", channel=["api"]),
        lists={"treasury": tax_ids("22222222"), "accounts": ibans(1, 2)},
    )
    blocks = messages.rules_page(rules, IN_FORCE)
    _, table, heading, lists = blocks
    assert "Діють з 14.10.2026 12:00, реліз №12" in text_of(blocks)
    assert isinstance(table, Table)
    codes, accounts = "«Список кодів»", "«Список рахунків»"
    post = "провести без людини"
    assert table.rows == (
        ("1", "Правило budget", f"отримувач зі списку {codes}", post, "Штрафи за затримку"),
        (
            "2",
            "Правило own",
            f"клієнт зі списку {codes}; отримувач зі списку {accounts}",
            post,
            "",
        ),
        ("3", "Правило rest", "канал: API", "відмовити", ""),
        ("", "Дивиться людина", "решта документів", "передати людині", ""),
    )
    assert heading == Heading(text="Списки")
    assert isinstance(lists, Table)
    assert set(lists.rows) == {
        ("Список кодів", "коди", "1"),
        ("Список рахунків", "рахунки", "2"),
    }
    assert len(messages.rules_page(NEW, IN_FORCE)) == 2, "no lists, no table of them"
