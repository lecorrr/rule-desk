"""Documents, rules and strategies that several tests share."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

from hypothesis import strategies as st

from lab.bank import world as bank_world
from ruledesk.core.deciding import Case, Posted
from ruledesk.core.model import Conditions, Document, Facts, RuleSet
from ruledesk.core.policy import Policy
from ruledesk.core.reading import read_model

NOON = datetime(2026, 10, 14, 9, 0, tzinfo=UTC)
"""A Wednesday, noon in Kyiv."""


def iban(number: int) -> str:
    return bank_world.iban(0, number)


DOCUMENT = Document(
    id=1,
    client_code="11111111",
    payee_iban=iban(1),
    payee_tax_id="22222222",
    amount=100_000,
    purpose="Оплата за оренду приміщення, жовтень 2026",
    channel="web",
    submitted_at=NOON,
)


def document(**fields: Any) -> Document:
    return replace(DOCUMENT, **fields)


def case(facts: Facts | None = None, **fields: Any) -> Case:
    return Case(document(**fields), facts or Facts())


def rule(rule_id: str, action: str = "post", **when: Any) -> dict[str, Any]:
    return {"id": rule_id, "title": f"Правило {rule_id}", "action": action, "when": when}


def rule_set(*rules: Mapping[str, Any], lists: Mapping[str, Any] | None = None) -> RuleSet:
    return RuleSet.model_validate(
        {
            "rules": list(rules),
            "default": {"action": "review", "title": "Дивиться людина"},
            "lists": lists or {},
        }
    )


def tax_ids(*entries: str) -> dict[str, Any]:
    return {"kind": "tax_id", "title": "Список кодів", "entries": list(entries)}


def ibans(*numbers: int) -> dict[str, Any]:
    return {"kind": "iban", "title": "Список рахунків", "entries": [iban(n) for n in numbers]}


POLICY_TEXT = """\
reviewers: [O.Koval, i.bondar]
risk_officers: [n.shevchuk]
replay: {days: 30, documents: 1000}
high_impact:
  changed_percent: 1.5
  newly_posted_per_day: 1 000.00
  payment_without_person: 500 000.00
  client_day_without_person: 10 000.00
windows:
  - {days: [mon, tue, wed, thu], hours: 10:00-16:00}
  - {days: [fri], hours: 10:00-12:00}
freezes:
  - {first: 2026-12-28, last: 2027-01-03, title: Закриття року}
test: {documents: 100}
watch: {minutes: 120, documents: 1000, slack_percent: 50, slack_documents: 5, waiting_minutes: 10}
"""
POLICY = read_model(Policy, {"policy.yaml": POLICY_TEXT}, "policy.yaml")


# --- a rules repository

RULES = """\
# правила
rules:
  - id: budget
    title: Платежі до бюджету
    action: post
    when:
      payee: {in_list: treasury}
      amount: {at_most: 1 000 000.00}
      time: {between: 08:00-20:00}

  - id: too-large
    title: Великі суми
    action: review
    when:
      amount:
        over: "500 000"
default: {action: review, title: Нічого не підійшло}
"""
TREASURY = "kind: tax_id\ntitle: Казначейство\nentries: ['99000001']\n"
FILES = {"rules.yaml": RULES, "lists/treasury.yaml": TREASURY, "README.md": "# Правила"}


_REPOSITORY_POLICY = """\
reviewers: [o.koval, i.bondar]
risk_officers: [n.shevchuk]
replay: {days: 3, documents: 6}
high_impact:
  changed_percent: 60
  newly_posted_per_day: 100 000.00
  payment_without_person: 10 000.00
windows:
  - {days: [mon, tue, wed, thu, fri], hours: 10:00-16:00}
test: {documents: 3}
watch: {minutes: 60, documents: 3, slack_percent: 0, slack_documents: 1, waiting_minutes: 30}
"""
_REPOSITORY_CASES = f"""\
cases:
  - title: Найменша сума проходить без людини
    document:
      client: "11111111"
      payee_iban: {iban(1)}
      payee_tax_id: "22222222"
      amount: 1.00
      purpose: Оплата за папір
      submitted: 2026-10-14 11:20
    expect: {{action: post, rule: small}}
"""


def rules_file(limit: str = "1 000.00") -> str:
    return f"""\
rules:
  - id: small
    title: Невеликі суми
    action: post
    when:
      amount: {{at_most: {limit}}}
default: {{action: review, title: Дивиться людина}}
"""


def repository(limit: str = "1 000.00") -> dict[str, str]:
    return {
        "rules.yaml": rules_file(limit),
        "cases.yaml": _REPOSITORY_CASES,
        "policy.yaml": _REPOSITORY_POLICY,
    }


REPOSITORY = repository()


# --- strategies over a small world, so that rules and documents often meet

_CLIENTS = ("11111111", "11111112", "11111113")
_PAYEES = ("22222221", "22222222", "22222223")
_LIMITS = ("100.00", "500.00", "1 000.00", "5 000.00")
_AMOUNTS = (1, 9_999, 10_000, 10_001, 50_000, 50_001, 100_000, 100_001, 500_000, 500_001)
_WORDS = ("оплата", "оренда", "заробітна", "плата", "аванс", "кредиту", "Kредит", "за", "2026")
_TERMS = ("оренд", "орен", "заробітн плат", "плат", "аванс", "кредит", "опл за")
_TIMES = ("00:00-08:00", "08:00-12:00", "08:00-20:00", "12:00-13:00", "18:00-23:59")


def _limits(over: str, at_most: str, values: tuple[Any, ...]) -> st.SearchStrategy[dict[str, Any]]:
    pairs = [{over: a, at_most: b} for i, a in enumerate(values) for b in values[i + 1 :]]
    single = [{key: value} for key in (over, at_most) for value in values]
    return st.sampled_from(single + pairs)


def _one_or_both(first: st.SearchStrategy[Any], second: st.SearchStrategy[Any], *names: str) -> Any:
    a, b = names
    return st.one_of(
        st.fixed_dictionaries({a: first}),
        st.fixed_dictionaries({b: second}),
        st.fixed_dictionaries({a: first, b: second}),
    )


_LISTS = st.fixed_dictionaries(
    {
        name: st.sets(st.sampled_from(codes)).map(lambda found: tax_ids(*sorted(found)))
        for name, codes in (("a", _CLIENTS), ("b", _CLIENTS), ("c", _PAYEES), ("d", _PAYEES))
    }
    | {name: st.sets(st.integers(1, 3)).map(lambda found: ibans(*sorted(found))) for name in "ef"}
)
_DAYS = st.sampled_from((1, 10, 30))
_SOME_TERMS = st.sets(st.sampled_from(_TERMS), min_size=1, max_size=3).map(sorted)

CONDITIONS = st.fixed_dictionaries(
    {},
    optional={
        "amount": _limits("over", "at_most", _LIMITS),
        "client": _one_or_both(
            st.sampled_from("ab"), st.sampled_from("ab"), "in_list", "not_in_list"
        ),
        "payee": st.one_of(
            _one_or_both(
                st.sampled_from("cdef"), st.sampled_from("cdef"), "in_list", "not_in_list"
            ),
            _one_or_both(_DAYS, _DAYS, "known_for_days", "newer_than_days"),
        ),
        "purpose": _one_or_both(_SOME_TERMS, _SOME_TERMS, "contains_any", "contains_none"),
        "channel": st.sets(st.sampled_from(("web", "file", "api")), min_size=1).map(sorted),
        "time": st.one_of(
            st.fixed_dictionaries({"between": st.sampled_from(_TIMES)}),
            st.fixed_dictionaries({"outside": st.sampled_from(_TIMES)}),
        ),
        "weekday": st.sets(st.sampled_from(("mon", "wed", "sat")), min_size=1).map(sorted),
        "today": st.one_of(
            _limits("total_over", "total_at_most", _LIMITS),
            _limits("count_over", "count_at_most", (1, 2, 3)),
        ),
        "repeated": st.sampled_from([{"within_hours": hours} for hours in (1, 24)]),
    },
).filter(bool)

RULE_SETS = st.builds(
    lambda rules, lists: rule_set(
        *(rule(f"r{i}", action, **when) for i, (action, when) in enumerate(rules)), lists=lists
    ),
    st.lists(
        st.tuples(st.sampled_from(("post", "post", "review", "reject")), CONDITIONS),
        min_size=1,
        max_size=5,
    ),
    _LISTS,
)

_MOMENTS = st.sampled_from(
    [
        NOON + timedelta(days=days, hours=hours)
        for days in (-2, 0, 3)  # Monday, Wednesday, Saturday
        for hours in (-9, -4, 0, 7)
    ]
)

DOCUMENTS = st.builds(
    document,
    client_code=st.sampled_from(_CLIENTS),
    payee_iban=st.integers(1, 3).map(iban),
    payee_tax_id=st.sampled_from(_PAYEES),
    amount=st.sampled_from(_AMOUNTS),
    purpose=st.lists(st.sampled_from(_WORDS), min_size=1, max_size=4).map(" ".join),
    channel=st.sampled_from(("web", "file", "api")),
    submitted_at=_MOMENTS,
)


def _with_facts(found: Document, paid_days: float | None, same_hours: float | None) -> Case:
    def ago(**span: float) -> datetime:
        return found.submitted_at - timedelta(**span)

    return Case(
        found,
        Facts(
            payee_paid_since=None if paid_days is None else ago(days=paid_days),
            same_payment_at=None if same_hours is None else ago(hours=same_hours),
        ),
    )


CASES = st.builds(
    _with_facts,
    DOCUMENTS,
    st.sampled_from((None, 0.5, 1, 9.9, 10, 30, 400)),
    st.sampled_from((None, 0.1, 1, 1.1, 24, 25)),
)


@st.composite
def case_lists(draw: st.DrawFn, max_size: int = 12) -> list[Case]:
    """Cases with ids of their own, as documents have them."""
    drawn = draw(st.lists(CASES, max_size=max_size))
    return [Case(replace(c.document, id=number), c.facts) for number, c in enumerate(drawn)]


POSTED = st.builds(Posted, st.sampled_from((0, *_AMOUNTS)), st.integers(0, 4))


def condition_names() -> set[str]:
    """Every condition that the rule language has, read from the model itself."""
    names = set()
    for part, field in Conditions.model_fields.items():
        inner = [t for t in getattr(field.annotation, "__args__", ()) if hasattr(t, "model_fields")]
        names |= {f"{part}.{leaf}" for leaf in inner[0].model_fields} if inner else {part}
    return names
