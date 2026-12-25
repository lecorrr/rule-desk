"""Documents, rules and strategies that several tests share."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from hypothesis import strategies as st

from lab.bank import world as bank_world
from ruledesk.core.model import RuleSet


def iban(number: int) -> str:
    return bank_world.iban(0, number)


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


# --- strategies over a small world, so that rules and documents often meet

_CLIENTS = ("11111111", "11111112", "11111113")
_PAYEES = ("22222221", "22222222", "22222223")
_LIMITS = ("100.00", "500.00", "1 000.00", "5 000.00")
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
