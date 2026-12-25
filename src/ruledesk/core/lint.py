"""What can be said about a rule set without a single document.

Which rules can never decide anything, and how much could pass without a person if every client did
the most that the rules allow. Both are certain: a rule is reported only when no document can reach
it, and the ceiling holds for every document there could be.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from ruledesk.core.model import Action, Channel, RuleList, RuleSet, Weekday, conditions_of
from ruledesk.core.search import term_words

type Conds = Mapping[str, Any]
"""The conditions of one rule by their names, see `conditions_of`."""
type Lists = Mapping[str, RuleList]

# --- does one condition follow from the conditions of another rule?


def _at_least(by: Conds, value: Any, *names: str) -> bool:
    return any(name in by and by[name] >= value for name in names)


def _at_most(by: Conds, value: Any, *names: str) -> bool:
    return any(name in by and by[name] <= value for name in names)


def _in_list(who: str, name: str, by: Conds, lists: Lists) -> bool:
    other = lists.get(by.get(f"{who}.in_list", ""))
    this = lists[name]
    return other is not None and other.kind is this.kind and other.entries <= this.entries


def _not_in_list(who: str, name: str, by: Conds, lists: Lists) -> bool:
    this = lists[name]
    inside, outside = (
        lists.get(by.get(f"{who}.in_list", "")),
        lists.get(by.get(f"{who}.not_in_list", "")),
    )
    if inside is not None and inside.kind is this.kind and not inside.entries & this.entries:
        return True
    return outside is not None and outside.kind is this.kind and this.entries <= outside.entries


def _term_follows(term: str, by: str) -> bool:
    """Every text that has `by` in it has `term` in it too."""
    words, longer = term_words(term), term_words(by)
    return any(
        all(longer[start + i].startswith(word) for i, word in enumerate(words))
        for start in range(len(longer) - len(words) + 1)
    )


def _each_follows_from_one(terms: frozenset[str], sources: frozenset[str]) -> bool:
    return all(any(_term_follows(term, source) for term in terms) for source in sources)


FOLLOWS: dict[str, Callable[[Any, Conds, Lists], bool]] = {
    "amount.over": lambda limit, by, _: _at_least(by, limit, "amount.over"),
    "amount.at_most": lambda limit, by, _: _at_most(
        by, limit, "amount.at_most", "today.total_at_most"
    ),
    "client.in_list": lambda name, by, lists: _in_list("client", name, by, lists),
    "client.not_in_list": lambda name, by, lists: _not_in_list("client", name, by, lists),
    "payee.in_list": lambda name, by, lists: _in_list("payee", name, by, lists),
    "payee.not_in_list": lambda name, by, lists: _not_in_list("payee", name, by, lists),
    "payee.known_for_days": lambda days, by, _: _at_least(by, days, "payee.known_for_days"),
    "payee.newer_than_days": lambda days, by, _: _at_most(by, days, "payee.newer_than_days"),
    "purpose.contains_any": lambda terms, by, _: (
        "purpose.contains_any" in by and _each_follows_from_one(terms, by["purpose.contains_any"])
    ),
    "purpose.contains_none": lambda terms, by, _: (
        "purpose.contains_none" in by and _each_follows_from_one(by["purpose.contains_none"], terms)
    ),
    "channel": lambda channels, by, _: by.get("channel", frozenset(Channel)) <= channels,
    "time.between": lambda hours, by, _: (
        "time.between" in by
        and hours.start <= by["time.between"].start
        and by["time.between"].end <= hours.end
    ),
    "time.outside": lambda hours, by, _: (
        (
            "time.outside" in by
            and by["time.outside"].start <= hours.start
            and hours.end <= by["time.outside"].end
        )
        or (
            "time.between" in by
            and (by["time.between"].end <= hours.start or hours.end <= by["time.between"].start)
        )
    ),
    "weekday": lambda days, by, _: by.get("weekday", frozenset(Weekday)) <= days,
    "today.total_over": lambda limit, by, _: _at_least(
        by, limit, "today.total_over", "amount.over"
    ),
    "today.total_at_most": lambda limit, by, _: _at_most(by, limit, "today.total_at_most"),
    "today.count_over": lambda limit, by, _: limit == 0 or _at_least(by, limit, "today.count_over"),
    "today.count_at_most": lambda limit, by, _: _at_most(by, limit, "today.count_at_most"),
    "repeated.within_hours": lambda hours, by, _: _at_most(by, hours, "repeated.within_hours"),
}


def _all_follow(conditions: Conds, by: Conds, lists: Lists) -> bool:
    return all(FOLLOWS[name](value, by, lists) for name, value in conditions.items())


# --- rules that never decide

_OPPOSITES = (
    ("payee.known_for_days", "payee.newer_than_days"),
    ("amount.over", "amount.at_most"),
    ("amount.over", "today.total_at_most"),
    ("today.total_over", "today.total_at_most"),
    ("today.count_over", "today.count_at_most"),
)
"""More than the first and at most the second: impossible when the first is not the smaller one."""


def _contradicts_itself(conds: Conds, lists: Lists) -> bool:
    if any(
        low in conds and high in conds and conds[low] >= conds[high] for low, high in _OPPOSITES
    ):
        return True
    for who in ("client", "payee"):
        inside = lists.get(conds.get(f"{who}.in_list", ""))
        outside = lists.get(conds.get(f"{who}.not_in_list", ""))
        if inside is not None and not inside.entries:
            return True
        if inside and outside and inside.kind is outside.kind and inside.entries <= outside.entries:
            return True
    wanted, unwanted = conds.get("purpose.contains_any"), conds.get("purpose.contains_none")
    return bool(wanted and unwanted and _each_follows_from_one(unwanted, wanted))


@dataclass(frozen=True, slots=True)
class DeadRule:
    """A rule that decides nothing: it contradicts itself, or `taken_by` always comes first."""

    rule_id: str
    taken_by: str | None
    changes_action: bool
    """Whoever wrote the rule expects another result than the one documents really get."""


def dead_rules(rules: RuleSet) -> list[DeadRule]:
    found = []
    earlier: list[tuple[str, Action, Conds]] = []
    for rule in rules.rules:
        conds = conditions_of(rule.when)
        if _contradicts_itself(conds, rules.lists):
            found.append(DeadRule(rule.id, None, changes_action=True))
            continue
        for other_id, action, other in earlier:
            if _all_follow(other, conds, rules.lists):
                found.append(DeadRule(rule.id, other_id, changes_action=action is not rule.action))
                break
        else:
            earlier.append((rule.id, rule.action, conds))
    return found


# --- how much could pass


@dataclass(frozen=True, slots=True)
class Ceiling:
    """The most that could be posted without a person, in kopiykas. None is no limit at all."""

    payment: int | None
    """In one payment."""
    client_day: int | None
    """To one client in one day, however many payments that is."""


def ceiling(rules: RuleSet) -> Ceiling:
    caps = _caps(rules).values()
    return Ceiling(
        _highest([0, *(cap.payment for cap in caps)]),
        _highest([0, *(cap.client_day for cap in caps)]),
    )


def _caps(rules: RuleSet) -> dict[str, Ceiling]:
    """The most that each posting rule alone lets through."""
    dead = {rule.rule_id for rule in dead_rules(rules)}
    caps: dict[str, Ceiling] = {}
    stops: list[Conds] = []
    for rule in rules.rules:
        if rule.id in dead:
            continue
        conds = conditions_of(rule.when)
        if rule.action is Action.POST:
            caps[rule.id] = Ceiling(
                payment=_cap(conds, stops, rules.lists, ("amount", "today.total")),
                client_day=_cap(conds, stops, rules.lists, ("today.total",)),
            )
        else:
            stops.append(conds)
    return caps


@dataclass(frozen=True, slots=True)
class RaisedDay:
    """A rule that lets more through for one client in one day than it did before."""

    rule: str
    """Its title."""
    most: int | None


def raised_day(before: RuleSet, after: RuleSet) -> RaisedDay | None:
    """The one that lets the most through. A ceiling over all rules would not show it as long as any
    of them has no daily limit, and one to the treasury seldom has."""
    earlier = _caps(before)
    titles = {rule.id: rule.title for rule in after.rules}
    raised = [
        RaisedDay(titles[rule_id], cap.client_day)
        for rule_id, cap in _caps(after).items()
        if is_higher(cap.client_day, earlier[rule_id].client_day if rule_id in earlier else 0)
    ]
    return max(raised, key=lambda one: (one.most is None, one.most or 0), default=None)


_LIMITS = {
    "amount": ("amount.at_most", "amount.over"),
    "today.total": ("today.total_at_most", "today.total_over"),
}


def _cap(
    conds: Conds, stops: Sequence[Conds], lists: Lists, measures: tuple[str, ...]
) -> int | None:
    """The limit under which a posting rule works: its own, or that of a rule before it which stops
    everything larger that this rule could match."""
    caps = []
    for at_most, over in (_LIMITS[measure] for measure in measures):
        if at_most in conds:
            caps.append(conds[at_most])
        for stop in stops:
            rest = {name: value for name, value in stop.items() if name != over}
            if over in stop and _all_follow(rest, conds, lists):
                caps.append(stop[over])
    return min(caps, default=None)


def _highest(caps: list[int | None]) -> int | None:
    known = [cap for cap in caps if cap is not None]
    return max(known) if len(known) == len(caps) else None


def is_higher(after: int | None, before: int | None) -> bool:
    """Whether one ceiling is above another, where None is no limit."""
    if before is None:
        return False
    return after is None or after > before
