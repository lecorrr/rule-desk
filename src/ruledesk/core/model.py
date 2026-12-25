"""The shared vocabulary: a document, what is known about it, the rules, and a decision.

Amounts are whole kopiykas (`int`). In the files people write, and in the stored content of a rule
set, they are hryvnias as text ("100 000.00"), so no float ever holds money. Moments are aware
datetimes in UTC; "today", "08:00" and "sat" mean the time in Kyiv.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import time

from pydantic_core import PydanticCustomError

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
