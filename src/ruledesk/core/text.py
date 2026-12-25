"""Text for people, before it takes the markup of a product.

Rule titles and issue titles are written by people and end up in pages and comments. Nobody builds
markup here: each adapter turns these blocks into its own, and escapes what is in them.
"""

from __future__ import annotations


def number(value: int) -> str:
    return f"{value:,}".replace(",", "\u00a0")


def counted(count: int, one: str, few: str, many: str) -> str:
    """`1 документ`, `3 документи`, `11 документів`, `21 документ`."""
    word = many
    if count % 100 not in (11, 12, 13, 14):
        word = {1: one, 2: few, 3: few, 4: few}.get(count % 10, many)
    return f"{number(count)} {word}"


def documents(count: int) -> str:
    return counted(count, "документ", "документи", "документів")


def of_documents(count: int) -> str:
    """The same after a word that asks for the genitive: `чекає 3 документів`."""
    return counted(count, "документа", "документів", "документів")
