"""How terms are found in the purpose of a payment."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable

_APOSTROPHES = re.compile("['’ʼ`´′]")
_NOT_A_WORD = re.compile(r"[\W_]+")
_LOOKALIKES = str.maketrans("abcehikmoptxy", "авсенікмортху")
_MARKS = re.compile(r"[^\w\s]+")
_NOBODY_SEES = {"Cc", "Cf", "Me", "Mn"}
"""Control and format characters, and marks on the letter before."""
_FILLERS = re.compile("[\u115f\u1160\u3164\uffa0]")
"""Letters by their category, and blank."""


def searchable(text: str) -> str:
    """The words of a text, in a form in which equal words are equal.

    A purpose is typed by hand, so Latin letters stand among Cyrillic ones: by habit («iнвойс»), or
    to get past a rule. Both sides of a comparison go through here, so Latin words still match too.
    A character that nobody sees does not divide a word. Twice, because one between a letter and its
    mark would keep the two from becoming `й`.
    """
    folded = _seen(unicodedata.normalize("NFKC", _without_format(text)).casefold())
    folded = _APOSTROPHES.sub("", folded).translate(_LOOKALIKES)
    return _NOT_A_WORD.sub(" ", folded).strip()


def _without_format(text: str) -> str:
    return _MARKS.sub(lambda found: _keep(found.group(), {"Cf"}), text)


def _seen(text: str) -> str:
    return _MARKS.sub(lambda found: _keep(found.group(), _NOBODY_SEES), _FILLERS.sub("", text))


def _keep(marks: str, unwanted: set[str]) -> str:
    return "".join(mark for mark in marks if unicodedata.category(mark) not in unwanted)


def term_words(term: str) -> tuple[str, ...]:
    return tuple(searchable(term).split())


def finder(terms: frozenset[str]) -> Callable[[str], object]:
    """Finds any of the terms in a searchable text: beginnings of words that follow each other."""
    patterns = ("[^ ]* ".join(map(re.escape, term_words(term))) for term in sorted(terms))
    return re.compile(f"(?:^| )(?:{'|'.join(patterns)})").search
