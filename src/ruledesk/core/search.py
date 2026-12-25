"""How terms are found in the purpose of a payment."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable

_APOSTROPHES = re.compile("['’ʼ`´′]")
_NOT_A_WORD = re.compile(r"[\W_]+")
_LOOKALIKES = str.maketrans("abcehikmoptxy", "авсенікмортху")


def searchable(text: str) -> str:
    """The words of a text, in a form in which equal words are equal.

    A purpose is typed by hand, so Latin letters stand among Cyrillic ones: by habit («iнвойс»), or
    to get past a rule. Both sides of a comparison go through here, so Latin words still match too.
    """
    folded = unicodedata.normalize("NFKC", text).casefold()
    folded = _APOSTROPHES.sub("", folded).translate(_LOOKALIKES)
    return _NOT_A_WORD.sub(" ", folded).strip()


def term_words(term: str) -> tuple[str, ...]:
    return tuple(searchable(term).split())


def finder(terms: frozenset[str]) -> Callable[[str], object]:
    """Finds any of the terms in a searchable text: beginnings of words that follow each other."""
    patterns = ("[^ ]* ".join(map(re.escape, term_words(term))) for term in sorted(terms))
    return re.compile(f"(?:^| )(?:{'|'.join(patterns)})").search
