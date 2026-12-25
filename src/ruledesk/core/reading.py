"""The files of a rules repository: text to checked values, and every mistake with its line."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any, cast

import yaml
from pydantic import BaseModel, ValidationError

from ruledesk.core.model import Place, RuleList, RuleSet, used_lists
from ruledesk.errors import RuleDeskError

RULES_FILE = "rules.yaml"
LISTS_FOLDER = "lists/"
MAX_FILE_CHARS = 2_000_000
_MAX_DEPTH = 12

type Files = Mapping[str, str]
"""Path in the repository to its text."""


@dataclass(frozen=True, slots=True, order=True)
class Problem:
    """A mistake in a file. Line 0 is the file as a whole, no path is the change as a whole."""

    path: str
    line: int
    text: str

    def __str__(self) -> str:
        if not self.path:
            return self.text
        return f"{self.path}:{self.line}: {self.text}" if self.line else f"{self.path}: {self.text}"


class UnreadableError(RuleDeskError):
    def __init__(self, problems: list[Problem]) -> None:
        super().__init__("; ".join(map(str, problems)))
        self.problems = sorted(problems)


# --- YAML


class _Parsed:
    """A YAML file as mappings, sequences and text, with the line of everything in it.

    YAML's own types would turn 08:00 into a number and 1.10 into a float, so every scalar stays the
    text that somebody typed.
    """

    def __init__(self, path: str, text: str) -> None:
        self._path = path
        self._lines: dict[Place, int] = {}
        if len(text) > MAX_FILE_CHARS:
            raise self._refusal(0, "файл завеликий")
        if "\ufffd" in text:  # what bytes become that are no UTF-8
            line = text[: text.index("\ufffd")].count("\n") + 1
            raise self._refusal(line, "файл має бути в UTF-8")
        self._events = _events(path, text)
        self.value = self._document()

    def line_of(self, place: Place) -> int:
        """The line of a place, or of the nearest thing around it that is there."""
        while place not in self._lines and place:
            place = place[:-1]
        return self._lines[place]

    def _refusal(self, line: int, text: str) -> UnreadableError:
        return UnreadableError([Problem(self._path, line, text)])

    def _document(self) -> Any:
        next(self._events)  # the stream starts
        if isinstance(next(self._events), yaml.StreamEndEvent):
            raise self._refusal(0, "файл порожній")
        value = self._build(next(self._events), ())
        next(self._events)  # the document ends
        if not isinstance(more := next(self._events), yaml.StreamEndEvent):
            raise self._refusal(_line(more), "у файлі має бути один документ YAML")
        return value

    def _build(self, event: Any, place: Place) -> Any:
        if len(place) > _MAX_DEPTH:
            raise self._refusal(_line(event), "завелика вкладеність")
        if isinstance(event, yaml.AliasEvent) or event.anchor is not None:
            raise self._refusal(_line(event), "якорі та посилання YAML тут не підтримуються")
        if event.tag is not None and event.tag != "!":  # "!" is what a quoted text has
            raise self._refusal(_line(event), "теги YAML тут не підтримуються")
        self._lines[place] = _line(event)
        if isinstance(event, yaml.ScalarEvent):
            return event.value
        if isinstance(event, yaml.SequenceStartEvent):
            return self._sequence(place)
        return self._mapping(place)

    def _sequence(self, place: Place) -> list[Any]:
        items: list[Any] = []
        while not isinstance(item := next(self._events), yaml.SequenceEndEvent):
            items.append(self._build(item, (*place, len(items))))
        return items

    def _mapping(self, place: Place) -> dict[str, Any]:
        mapping: dict[str, Any] = {}
        while not isinstance(key := next(self._events), yaml.MappingEndEvent):
            if not isinstance(key, yaml.ScalarEvent):
                raise self._refusal(_line(key), "ключем може бути лише текст")
            if key.value in mapping:
                raise self._refusal(_line(key), f"ключ «{key.value}» уже є вище")
            mapping[key.value] = self._build(next(self._events), (*place, key.value))
            self._lines[(*place, key.value)] = _line(key)
        return mapping


def _line(event: Any) -> int:
    return int(event.start_mark.line) + 1


def _events(path: str, text: str) -> Iterator[Any]:
    loader = cast(Any, getattr(yaml, "CSafeLoader", yaml.SafeLoader))
    try:
        yield from yaml.parse(text, Loader=loader)
    except yaml.MarkedYAMLError as error:
        mark: Any = error.problem_mark
        text = f"це не YAML: {error.problem}"
        raise UnreadableError([Problem(path, mark.line + 1, text)]) from error
    except yaml.YAMLError as error:  # a character that YAML does not allow
        raise UnreadableError([Problem(path, 0, "це не YAML: недопустимий символ")]) from error


# --- from text to a model

_TEXTS: dict[str, Callable[[dict[str, Any]], str]] = {
    "missing": lambda _: "бракує цього ключа",
    "extra_forbidden": lambda _: "такого ключа немає",
    "enum": lambda ctx: f"має бути одне з: {ctx['expected'].replace(' or ', ', ')}",
    "string_type": lambda _: "тут має бути текст",
    "string_too_short": lambda ctx: f"закоротко, треба від {ctx['min_length']} символів",
    "string_too_long": lambda ctx: f"задовго, можна до {ctx['max_length']} символів",
    "string_pattern_mismatch": lambda _: (
        "лише малі латинські літери, цифри та дефіс, до 60 символів"
    ),
    "int_parsing": lambda _: "тут має бути ціле число",
    "greater_than_equal": lambda ctx: f"має бути не менше {ctx['ge']}",
    "less_than_equal": lambda ctx: f"має бути не більше {ctx['le']}",
    "too_short": lambda ctx: f"треба щонайменше {ctx['min_length']}",
    "too_long": lambda ctx: f"можна щонайбільше {ctx['max_length']}",
    "model_type": lambda _: "тут мають бути ключі зі значеннями",
    "dict_type": lambda _: "тут мають бути ключі зі значеннями",
    "tuple_type": lambda _: "тут має бути список",
    "frozen_set_type": lambda _: "тут має бути список",
    "date_from_datetime_parsing": lambda _: "дату пишіть так: 2026-12-31",
}


def _problems(error: ValidationError, path: str, parsed: _Parsed) -> list[Problem]:
    found = []
    errors = error.errors()
    for item in errors:
        ctx = item.get("ctx", {})
        place: Place = tuple(ctx.get("at") or item["loc"])
        inside = any(other["loc"][: len(place)] == place != other["loc"] for other in errors)
        if item["type"] == "too_short" and inside:
            continue  # only an echo: the items are there, and their own mistakes are listed
        known = _TEXTS.get(item["type"])
        text = known(ctx) if known else item["msg"]
        where = ".".join(str(part + 1) if isinstance(part, int) else part for part in place)
        found.append(Problem(path, parsed.line_of(place), f"{where}: {text}" if where else text))
    return found


def read_model[M: BaseModel](model: type[M], files: Files, path: str) -> M:
    """One file of the repository as `model`."""
    if path not in files:
        raise UnreadableError([Problem(path, 0, "немає такого файлу")])
    parsed = _Parsed(path, files[path])
    try:
        return model.model_validate(parsed.value)
    except ValidationError as error:
        raise UnreadableError(_problems(error, path, parsed)) from error


# --- the rules


def list_name(path: str) -> str | None:
    """`lists/budget.yaml` is the list `budget`."""
    if not (path.startswith(LISTS_FOLDER) and path.endswith(".yaml")):
        return None
    return path.removeprefix(LISTS_FOLDER).removesuffix(".yaml")


def read_rules(files: Files) -> RuleSet:
    """The rule set of a repository: its rules in order, with the lists they name.

    Every list is read, a broken one is a problem even while no rule names it.
    """
    problems: list[Problem] = []
    lists: dict[str, RuleList] = {}
    for path in sorted(files):
        if (name := list_name(path)) is not None:
            try:
                lists[name] = read_model(RuleList, files, path)
            except UnreadableError as error:
                problems += error.problems
    if RULES_FILE not in files:
        raise UnreadableError([*problems, Problem(RULES_FILE, 0, "немає такого файлу")])
    parsed = _Parsed(RULES_FILE, files[RULES_FILE])
    if isinstance(parsed.value, dict) and "lists" in parsed.value:
        line = parsed.line_of(("lists",))
        problems.append(Problem(RULES_FILE, line, f"списки лежать у теці {LISTS_FOLDER}"))
    if problems:
        raise UnreadableError(problems)
    try:
        everything = RuleSet.model_validate({**_mapping(parsed.value), "lists": lists})
    except ValidationError as error:
        raise UnreadableError(_problems(error, RULES_FILE, parsed)) from error
    return everything.model_copy(update={"lists": used_lists(everything.rules, lists)})


def _mapping(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise UnreadableError([Problem(RULES_FILE, 1, "тут мають бути ключі rules і default")])
    return value


def lines_of(files: Files, path: str, *places: Place) -> list[int]:
    """Where things start in a file that has already been read."""
    parsed = _Parsed(path, files[path])
    return [parsed.line_of(place) for place in places]
