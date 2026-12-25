"""The shared vocabulary: a document, what is known about it, the rules, and a decision.

Amounts are whole kopiykas (`int`). In the files people write, and in the stored content of a rule
set, they are hryvnias as text ("100 000.00"), so no float ever holds money. Moments are aware
datetimes in UTC; "today", "08:00" and "sat" mean the time in Kyiv.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, time
from enum import StrEnum
from functools import cached_property
from typing import Annotated, Any, Self
from zoneinfo import ZoneInfo

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    PlainSerializer,
    model_validator,
)
from pydantic_core import PydanticCustomError

from ruledesk.core.search import term_words

KYIV = ZoneInfo("Europe/Kyiv")
DEFAULT_RULE_ID = "default"
MAX_RULES = 300
MAX_LIST_ENTRIES = 20_000
_SHORTEST_TERM = 3


class Action(StrEnum):
    """What happens to a document. The order is the strictness, from the loosest."""

    POST = "post"
    REVIEW = "review"
    REJECT = "reject"


class Channel(StrEnum):
    """How the client sent the document."""

    WEB = "web"
    FILE = "file"
    API = "api"


class Weekday(StrEnum):
    MON = "mon"
    TUE = "tue"
    WED = "wed"
    THU = "thu"
    FRI = "fri"
    SAT = "sat"
    SUN = "sun"


WEEKDAYS = tuple(Weekday)


@dataclass(frozen=True, slots=True)
class Document:
    """A payment document in hryvnias, as far as the rules look at it."""

    id: int
    client_code: str
    payee_iban: str
    payee_tax_id: str
    amount: int
    purpose: str
    channel: str
    submitted_at: datetime


@dataclass(frozen=True, slots=True)
class Facts:
    """What the bank knew about a document when it was decided. No rule set changes these."""

    payee_paid_since: datetime | None = None
    """When the first payment of this client to this payee was posted."""
    same_payment_at: datetime | None = None
    """When this client last sent the same amount to the same payee before this document."""


@dataclass(frozen=True, slots=True)
class Decision:
    action: Action
    rule_id: str


# --- values as people write them


type Place = tuple[str | int, ...]


def refuse(kind: str, message: str, at: Place | None = None) -> PydanticCustomError:
    """An error with a text for people. `at` is for a check over several parts: where to look."""
    return PydanticCustomError(kind, "{text}", {"text": message, "at": at})


_AMOUNT = re.compile(r"(?:\d{1,3}(?:[ _\u00a0]\d{3})+|\d+)(?:\.(\d{1,2}))?")


def parse_hryvnias(value: object) -> int:
    """`100 000.50` as text to kopiykas."""
    if not isinstance(value, str):
        raise refuse("amount", "сума має бути текстом, наприклад 100 000.00")
    text = value.strip()
    if not _AMOUNT.fullmatch(text):
        raise refuse("amount", f"«{text}» не схоже на суму; пишіть, наприклад, 100 000.00")
    whole, _, cents = text.partition(".")
    kopiykas = int(re.sub(r"\D", "", whole)) * 100 + int(cents.ljust(2, "0"))
    if not 0 < kopiykas < 10**15:
        raise refuse("amount", f"сума {text} поза межами від 0.01 до 9 999 999 999 999.99")
    return kopiykas


def hryvnias(kopiykas: int) -> str:
    """Kopiykas to `100000.50`, the exact text that `parse_hryvnias` reads back."""
    return f"{kopiykas // 100}.{kopiykas % 100:02d}"


def money(kopiykas: int) -> str:
    """The same for people: `100 000.50 грн`, which does not break at the end of a line."""
    return f"{kopiykas // 100:,}.{kopiykas % 100:02d} грн".replace(",", " ").replace(" ", "\u00a0")


@dataclass(frozen=True, slots=True)
class Hours:
    """A part of one day in Kyiv, from `start` until just before `end`."""

    start: time
    end: time

    def __contains__(self, moment: time) -> bool:
        return self.start <= moment < self.end

    def __str__(self) -> str:
        return f"{self.start:%H:%M}-{self.end:%H:%M}"


_HOURS = re.compile(r"([01]\d|2[0-3]):([0-5]\d)\s*-\s*([01]\d|2[0-3]):([0-5]\d)")


def parse_hours(value: object) -> Hours:
    if isinstance(value, Hours):
        return value
    match = _HOURS.fullmatch(str(value).strip())
    if match is None:
        raise refuse(
            "hours", f"«{value}» не схоже на проміжок часу; пишіть, наприклад, 08:00-20:00"
        )
    from_hour, from_minute, to_hour, to_minute = map(int, match.groups())
    hours = Hours(time(from_hour, from_minute), time(to_hour, to_minute))
    if hours.start >= hours.end:
        raise refuse("hours", f"проміжок {hours} має починатися раніше, ніж закінчується")
    return hours


def is_iban(value: str) -> bool:
    """A Ukrainian IBAN whose check digits are right."""
    if not re.fullmatch(r"UA\d{27}", value):
        return False
    return int(value[4:] + "3010" + value[2:4]) % 97 == 1  # U is 30, A is 10


def is_tax_id(value: str) -> bool:
    """The code of a company (8 digits) or of a sole trader (10)."""
    return re.fullmatch(r"\d{8}|\d{10}", value) is not None


def _one_line(value: str) -> str:
    if not value.isprintable():
        raise refuse("text", "текст має бути в один рядок, без службових символів")
    return value


def _long_enough(term: str) -> str:
    """One without letters would be found in every purpose."""
    if sum(map(len, term_words(term))) < _SHORTEST_TERM:
        raise refuse("term", f"у «{term}» має бути щонайменше {_SHORTEST_TERM} літери або цифри")
    return term


Kopiykas = Annotated[int, BeforeValidator(parse_hryvnias), PlainSerializer(hryvnias)]
HoursText = Annotated[Hours, BeforeValidator(parse_hours), PlainSerializer(str)]
Slug = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9-]{0,59}$")]
Title = Annotated[str, Field(min_length=3, max_length=120), AfterValidator(_one_line)]
Days = Annotated[int, Field(ge=1, le=3650)]
Term = Annotated[str, Field(max_length=60), AfterValidator(_one_line), AfterValidator(_long_enough)]
Terms = Annotated[frozenset[Term], Field(min_length=1, max_length=50), PlainSerializer(sorted)]
Channels = Annotated[frozenset[Channel], Field(min_length=1), PlainSerializer(sorted)]
Weekdays = Annotated[frozenset[Weekday], Field(min_length=1), PlainSerializer(sorted)]


class Strict(BaseModel):
    """Something people write. Unknown keys are errors, or a misspelt condition would be none."""

    model_config = ConfigDict(extra="forbid", frozen=True, arbitrary_types_allowed=True)


class _Part(Strict):
    """One condition of a rule. Everything that is set in it has to hold."""

    @model_validator(mode="after")
    def _is_not_empty(self) -> Self:
        if not self.model_fields_set or all(
            getattr(self, n) is None for n in type(self).model_fields
        ):
            names = ", ".join(type(self).model_fields)
            raise refuse("empty", f"умова порожня; можливі: {names}")
        return self


class AmountPart(_Part):
    over: Kopiykas | None = None
    at_most: Kopiykas | None = None

    @model_validator(mode="after")
    def _leaves_some_amounts(self) -> Self:
        if self.over is not None and self.at_most is not None and self.over >= self.at_most:
            raise refuse(
                "empty_range", "over має бути меншим за at_most, інакше правило не спрацює ніколи"
            )
        return self


class ClientPart(_Part):
    in_list: Slug | None = None
    not_in_list: Slug | None = None


class PayeePart(_Part):
    in_list: Slug | None = None
    not_in_list: Slug | None = None
    known_for_days: Days | None = None
    """The client's first posted payment to this payee is at least so many days old."""
    newer_than_days: Days | None = None
    """The opposite: never paid before, or for the first time less than so many days ago."""


class PurposePart(_Part):
    """Terms are beginnings of words that follow each other: `заробітн плат` is in
    «Виплата заробітної плати за жовтень»."""

    contains_any: Terms | None = None
    contains_none: Terms | None = None


class TimePart(_Part):
    between: HoursText | None = None
    outside: HoursText | None = None

    @model_validator(mode="after")
    def _has_one_condition(self) -> Self:
        if self.between is not None and self.outside is not None:
            raise refuse("both", "або between, або outside, не обидва")
        return self


class TodayPart(_Part):
    """What this client had posted automatically today, this document included."""

    total_over: Kopiykas | None = None
    total_at_most: Kopiykas | None = None
    count_over: Annotated[int, Field(ge=0, le=1_000_000)] | None = None
    count_at_most: Annotated[int, Field(ge=1, le=1_000_000)] | None = None


class RepeatedPart(_Part):
    """The client sent the same amount to the same payee shortly before."""

    within_hours: Annotated[int, Field(ge=1, le=720)]


class Conditions(_Part):
    """Everything that is set has to hold for the rule to match."""

    amount: AmountPart | None = None
    client: ClientPart | None = None
    payee: PayeePart | None = None
    purpose: PurposePart | None = None
    channel: Channels | None = None
    time: TimePart | None = None
    weekday: Weekdays | None = None
    today: TodayPart | None = None
    repeated: RepeatedPart | None = None


class Rule(Strict):
    id: Slug
    title: Title
    action: Action
    when: Conditions
    note: Annotated[str, Field(max_length=500)] | None = None
    """Why the rule is there, for whoever reads it in two years."""


class Fallback(Strict):
    """What happens when no rule matches. Never posted: silence is not a permission."""

    action: Action
    title: Title

    @model_validator(mode="after")
    def _never_posts(self) -> Self:
        if self.action is Action.POST:
            raise refuse("default_posts", "не може бути post: без правила документ дивиться людина")
        return self


class ListKind(StrEnum):
    IBAN = "iban"
    TAX_ID = "tax_id"


class RuleList(Strict):
    kind: ListKind
    title: Title
    entries: Annotated[frozenset[str], Field(max_length=MAX_LIST_ENTRIES), PlainSerializer(sorted)]

    @model_validator(mode="after")
    def _entries_fit_the_kind(self) -> Self:
        fits = is_iban if self.kind is ListKind.IBAN else is_tax_id
        wrong = sorted(entry for entry in self.entries if not fits(entry))
        if wrong:
            what = {
                ListKind.IBAN: "IBAN з правильними контрольними цифрами",
                ListKind.TAX_ID: "код із 8 чи 10 цифр",
            }[self.kind]
            raise refuse("list_entry", f"не {what}: {', '.join(wrong[:5])}")
        return self


class RuleSet(Strict):
    """The rules in their order, with the lists they name. The first rule that matches decides."""

    rules: Annotated[tuple[Rule, ...], Field(min_length=1, max_length=MAX_RULES)]
    default: Fallback
    lists: dict[Slug, RuleList] = {}

    @model_validator(mode="after")
    def _ids_are_unique(self) -> Self:
        seen = {DEFAULT_RULE_ID}
        for index, rule in enumerate(self.rules):
            if rule.id in seen:
                raise refuse("rule_id", f"id «{rule.id}» уже зайнятий", ("rules", index, "id"))
            seen.add(rule.id)
        return self

    @model_validator(mode="after")
    def _lists_exist(self) -> Self:
        for index, rule in enumerate(self.rules):
            for condition, name in list_uses(rule):
                at: Place = ("rules", index, "when", *condition.split("."))
                if name not in self.lists:
                    raise refuse("unknown_list", f"немає списку «{name}»", at)
                if self.lists[name].kind not in _KINDS_FOR[condition]:
                    raise refuse("list_kind", f"список «{name}» не того виду для {condition}", at)
        return self

    @cached_property
    def content(self) -> str:
        """The rule set as it is stored and fingerprinted: the same rules give the same text."""
        data = self.model_dump(mode="json", exclude_none=True)
        return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))

    @cached_property
    def digest(self) -> str:
        return digest_of(self.content)

    def rule(self, rule_id: str) -> Rule | None:
        return next((rule for rule in self.rules if rule.id == rule_id), None)


def digest_of(content: str) -> str:
    return hashlib.sha256(content.encode()).hexdigest()


def read_content(content: str, digest: str) -> RuleSet:
    """Stored content back to rules. Refuses content that is not what its digest says."""
    if digest_of(content) != digest:
        raise ValueError(f"the content of rule set {digest[:12]} does not have that digest")
    data: Any = json.loads(content)
    return RuleSet.model_validate(data)


def conditions_of(when: Conditions) -> dict[str, Any]:
    """Every condition that is set, by its name: `{"amount.over": 5000000, "channel": {...}}`."""
    found: dict[str, Any] = {}
    for name in Conditions.model_fields:
        part = getattr(when, name)
        if isinstance(part, _Part):
            leaves = ((f"{name}.{leaf}", getattr(part, leaf)) for leaf in type(part).model_fields)
            found.update({leaf: value for leaf, value in leaves if value is not None})
        elif part is not None:
            found[name] = part
    return found


_KINDS_FOR = {
    "client.in_list": frozenset({ListKind.TAX_ID}),
    "client.not_in_list": frozenset({ListKind.TAX_ID}),
    "payee.in_list": frozenset(ListKind),
    "payee.not_in_list": frozenset(ListKind),
}
"""The conditions that name a list, and the kinds of list that make sense there."""


def list_uses(rule: Rule) -> list[tuple[str, str]]:
    """The lists a rule names, as (condition, name of the list)."""
    return [(c, name) for c, name in conditions_of(rule.when).items() if c in _KINDS_FOR]


def used_lists(rules: tuple[Rule, ...], lists: Mapping[str, RuleList]) -> dict[str, RuleList]:
    """Only lists that a rule names are part of a rule set, so another one can change freely."""
    names = {name for rule in rules for _, name in list_uses(rule)}
    return {name: lists[name] for name in sorted(names) if name in lists}
