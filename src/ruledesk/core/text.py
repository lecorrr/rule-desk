"""Text for people, before it takes the markup of a product.

Rule titles and issue titles are written by people and end up in pages and comments. Nobody builds
markup here: each adapter turns these blocks into its own, and escapes what is in them.
"""

from __future__ import annotations

import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field


class _Text(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Link(_Text):
    text: str
    url: str


type Line = str | Link


class Heading(_Text):
    kind: Literal["heading"] = "heading"
    text: str


class Paragraph(_Text):
    kind: Literal["paragraph"] = "paragraph"
    lines: tuple[Line, ...]
    """Pieces of one paragraph, one after another."""


class Bullets(_Text):
    kind: Literal["bullets"] = "bullets"
    items: tuple[Line, ...]


class Table(_Text):
    kind: Literal["table"] = "table"
    header: tuple[str, ...]
    rows: tuple[tuple[Line, ...], ...]


type Block = Annotated[Heading | Paragraph | Bullets | Table, Field(discriminator="kind")]
type Blocks = tuple[Block, ...]


def paragraph(*lines: Line) -> Paragraph:
    return Paragraph(lines=lines)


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


_LINE_ENDS = re.compile("[\n\r\v\f\x1c-\x1e\x85\u2028\u2029]+")


def one_line(text: str) -> str:
    """Markup is made of lines, so text from outside must not start new ones."""
    return _LINE_ENDS.sub(" ", text)
