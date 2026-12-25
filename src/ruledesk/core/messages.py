"""Everything that people read about a change and about the rules, in Ukrainian.

What a text says is decided here, how a product marks it up is the business of its adapter.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import datetime
from typing import Any

from ruledesk.core.change import Change, Check, Role, Stage
from ruledesk.core.flow import InForce
from ruledesk.core.model import (
    DEFAULT_RULE_ID,
    KYIV,
    WEEKDAYS,
    Action,
    Channel,
    Decision,
    Rule,
    conditions_of,
    money,
)
from ruledesk.core.policy import Impact, percent
from ruledesk.core.replay import Comparison
from ruledesk.core.text import (
    Block,
    Blocks,
    Bullets,
    Table,
    counted,
    documents,
    number,
    of_documents,
    paragraph,
)

ACTIONS = {
    Action.POST: "провести без людини",
    Action.REVIEW: "передати людині",
    Action.REJECT: "відмовити",
}
CHANNELS = {Channel.WEB: "вебкабінет", Channel.FILE: "файл", Channel.API: "API"}
_DAYS = dict(zip(WEEKDAYS, ("пн", "вт", "ср", "чт", "пт", "сб", "нд"), strict=True))
_ROLES = {Role.REVIEWER: "інженер", Role.RISK_OFFICER: "ризик-офіцер"}


def moment(at: datetime) -> str:
    return f"{at.astimezone(KYIV):%d.%m.%Y %H:%M}"


# --- a rule in words

type Lists = dict[str, str]
"""Name of a list to its title."""


def _terms(terms: frozenset[str]) -> str:
    return ", ".join(f"«{term}…»" for term in sorted(terms))


PHRASES: dict[str, Callable[[Any, Lists], str]] = {
    "amount.over": lambda limit, _: f"сума понад {money(limit)}",
    "amount.at_most": lambda limit, _: f"сума до {money(limit)} включно",
    "client.in_list": lambda name, lists: f"клієнт зі списку «{lists[name]}»",
    "client.not_in_list": lambda name, lists: f"клієнта немає в списку «{lists[name]}»",
    "payee.in_list": lambda name, lists: f"отримувач зі списку «{lists[name]}»",
    "payee.not_in_list": lambda name, lists: f"отримувача немає в списку «{lists[name]}»",
    "payee.known_for_days": lambda days, _: f"клієнт платить цьому отримувачу вже {days} дн.",
    "payee.newer_than_days": lambda days, _: (
        f"отримувач новий: перший платіж йому був менш як {days} дн. тому або його ще не було"
    ),
    "purpose.contains_any": lambda terms, _: f"у призначенні є {_terms(terms)}",
    "purpose.contains_none": lambda terms, _: f"у призначенні немає {_terms(terms)}",
    "channel": lambda channels, _: (
        f"канал: {', '.join(CHANNELS[channel] for channel in sorted(channels))}"
    ),
    "time.between": lambda hours, _: f"подано {hours}",
    "time.outside": lambda hours, _: f"подано не в {hours}",
    "weekday": lambda days, _: f"дні: {', '.join(_DAYS[day] for day in WEEKDAYS if day in days)}",
    "today.total_over": lambda limit, _: f"за день разом із цим понад {money(limit)} без людини",
    "today.total_at_most": lambda limit, _: (
        f"за день разом із цим до {money(limit)} без людини включно"
    ),
    "today.count_over": lambda limit, _: (
        f"за день без людини вже {counted(limit, 'платіж', 'платежі', 'платежів')}"
    ),
    "today.count_at_most": lambda limit, _: (
        "за день разом із цим без людини не більше "
        f"{counted(limit, 'платежу', 'платежів', 'платежів')}"
    ),
    "repeated.within_hours": lambda hours, _: (
        f"така сама сума тому самому отримувачу за останні {hours} год"
    ),
}


def describe_rule(rule: Rule, lists: Lists) -> str:
    phrases = [PHRASES[name](value, lists) for name, value in conditions_of(rule.when).items()]
    return "; ".join(phrases)


def unproven(comparison: Comparison) -> str:
    """Why a forecast is worth nothing: the engine and the replay disagree about the past."""
    examples = "; ".join(
        f"документ {e.document_id}: рушій вирішив {decision(e.before)}, "
        f"а повтор дає {decision(e.after)}"
        for e in comparison.unproven_examples[:3]
    )
    return (
        "прогнозу немає, бо повтор розійшовся з рішеннями рушія: "
        f"{documents(comparison.unproven)}. {examples}"
    )


def decision(made: Decision) -> str:
    rule = "жодне правило" if made.rule_id == DEFAULT_RULE_ID else made.rule_id
    return f"{ACTIONS[made.action]} ({rule})"


# --- a check


def _limit(value: int | None) -> str:
    return "без межі" if value is None else money(value)


def _share(posted: int, decided: int) -> str:
    return f"{percent(posted, decided):.2f}% ({number(posted)})"


def headline(check: Check) -> str:
    """The result of a check in one line."""
    if not check.passed:
        return f"Помилок: {len(check.problems)}"
    if check.impact is None:
        return "Самі правила не змінюються"
    forecast = check.impact.forecast
    changed = percent(forecast.changed.count, forecast.documents.count)
    return (
        f"Інакше вирішиться {number(forecast.changed.count)} із "
        f"{of_documents(forecast.documents.count)} ({changed:.2f}%)"
    )


def facts(impact: Impact, days: int) -> list[tuple[str, str, str]]:
    """What a change moves, as (what, now, after it)."""
    forecast, before, after = impact.forecast, impact.before, impact.after
    decided = forecast.documents.count
    return [
        (
            f"Проводиться без людини, за {days} дн.",
            _share(forecast.posted_before.count, decided),
            _share(forecast.posted_after.count, decided),
        ),
        (
            "На суму",
            money(forecast.posted_before.amount),
            money(forecast.posted_after.amount),
        ),
        ("Найбільший платіж без людини", _limit(before.payment), _limit(after.payment)),
        ("Найбільше на клієнта за день", _limit(before.client_day), _limit(after.client_day)),
    ]


_MOST_ITEMS = 25
_LONGEST_ITEM = 400


def _short_list(items: Iterable[object]) -> Bullets:
    """A list that fits into a comment, whatever went wrong. Bitbucket and Jira have limits."""
    texts = [str(item) for item in items]
    shown = [t if len(t) <= _LONGEST_ITEM else f"{t[:_LONGEST_ITEM]}…" for t in texts[:_MOST_ITEMS]]
    if len(texts) > _MOST_ITEMS:
        shown.append(f"і ще {len(texts) - _MOST_ITEMS}")
    return Bullets(items=tuple(shown))


def check_report(check: Check) -> Blocks:
    """The whole result of a check, for the pull request and the page of the change."""
    if not check.passed:
        return (paragraph(f"{headline(check)}."), _short_list(check.problems))
    blocks: list[Block] = [paragraph(f"{headline(check)}.")]
    if check.remarks:
        blocks += [paragraph("Зауваження:"), _short_list(check.remarks)]
    if check.impact is not None and check.policy is not None:
        blocks += _impact(check.impact, check.policy.replay.days, check.checked_at)
    if check.why_high:
        blocks += [paragraph("Потрібен ризик-офіцер:"), _short_list(check.why_high)]
    return tuple(blocks)


def _impact(impact: Impact, days: int, at: datetime) -> list[Block]:
    forecast = impact.forecast
    replayed = counted(forecast.documents.count, "документі", "документах", "документах")
    return [
        Table(header=("", "Зараз", "Після зміни"), rows=tuple(facts(impact, days))),
        paragraph(
            f"Прогноз зроблено {moment(at)} на {replayed} за {days} дн. "
            "Кожне рішення рушія з тих днів спершу відтворено, розбіжностей немає."
        ),
        *_differences(forecast),
    ]


def _differences(comparison: Comparison) -> list[Block]:
    if not comparison.shifts:
        return []
    shifts = [
        (decision(s.before), decision(s.after), number(s.tally.count), money(s.tally.amount))
        for s in comparison.shifts[:20]
    ]
    examples = [
        (str(e.document_id), e.payee, money(e.amount), decision(e.before), decision(e.after))
        for e in comparison.examples
    ]
    return [
        Table(header=("Було", "Стане", "Документів", "Сума"), rows=tuple(shifts)),
        paragraph("Найбільші з них:"),
        Table(header=("Документ", "Отримувач", "Сума", "Було", "Стане"), rows=tuple(examples)),
    ]


# --- a change


def approval_line(change: Change) -> str:
    """Who approved, or who still has to."""
    if is_approved(change):
        return f"Погодили: {_approved_by(change)}"
    return f"Чекає: {'; '.join(change.waiting_for)}"


def is_approved(change: Change) -> bool:
    return change.stage in (Stage.APPROVED, Stage.DONE) or change.release is not None


def _approved_by(change: Change) -> str:
    return ", ".join(f"{a.login} ({_ROLES[a.role]})" for a in change.approvals)


# --- pages


def origin(in_force: InForce) -> str:
    if in_force.release is not None:
        return f"реліз №{in_force.release}"
    if in_force.rolled_back is not None:
        return f"після повернення релізу №{in_force.rolled_back}"
    return "перші правила"
