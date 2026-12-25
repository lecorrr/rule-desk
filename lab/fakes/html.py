"""Markup for the pages. Text is escaped unless it is markup already, so nobody can forget it."""

from __future__ import annotations

import html
import re
from collections.abc import Iterable

from markdown_it import MarkdownIt

_ALONE = frozenset({"input", "meta", "br"})
_MARKDOWN = MarkdownIt("commonmark", {"html": False}).enable(["table", "strikethrough"])


class Html(str):
    """Text that is markup."""

    __slots__ = ()


type Piece = str | int | Iterable[Piece]


def tag(name: str, /, *inside: Piece, **attributes: str | int | bool | None) -> Html:
    """`tag("a", "text", href="/")`. Names that Python keeps for itself end in an underscore."""
    written = "".join(
        f' {key.rstrip("_").replace("_", "-")}="{html.escape(str(value))}"'
        for key, value in attributes.items()
        if value is not None and value is not False
    )
    if name in _ALONE:
        return Html(f"<{name}{written}>")
    return Html(f"<{name}{written}>{join(inside)}</{name}>")


def join(pieces: Piece) -> Html:
    if isinstance(pieces, Html):
        return pieces
    if isinstance(pieces, str | int):
        return Html(html.escape(str(pieces)))
    return Html("".join(map(join, pieces)))


def link(text: Piece, url: str) -> Html:
    return tag("a", text, href=url)


def table(header: Iterable[Piece], rows: Iterable[Iterable[Piece]]) -> Html:
    head = tag("tr", [tag("th", cell) for cell in header])
    return tag("table", head, [tag("tr", [tag("td", cell) for cell in row]) for row in rows])


def button(text: str, url: str, /, **fields: str) -> Html:
    """A form with nothing to fill in."""
    hidden = [tag("input", type="hidden", name=name, value=value) for name, value in fields.items()]
    return tag("form", hidden, tag("button", text), method="post", action=url, class_="inline")


# --- texts as Bitbucket and Jira show them


def from_markdown(text: str) -> Html:
    return Html(_MARKDOWN.render(text))


_ANCHOR = re.compile(r"\{anchor:[^}]*\}")
_LINK = re.compile(r"\[([^|\]]*)\|([^\]]*)\]")


def _line(text: str) -> list[Piece]:
    """One line of wiki markup: links and entities. An anchor is there and shows nothing."""
    text = _ANCHOR.sub("", text)
    pieces: list[Piece] = []
    end = 0
    for found in _LINK.finditer(text):
        pieces += [html.unescape(text[end : found.start()])]
        pieces += [link(html.unescape(found[1]), found[2])]
        end = found.end()
    return [*pieces, html.unescape(text[end:])]


def _row(text: str, border: str, cell: str) -> Html:
    # A link has a border of its own inside.
    cells = re.split(re.escape(border) + r"(?![^\[]*\])", text.strip(border))
    return tag("tr", [tag(cell, _line(one)) for one in cells])


def from_wiki_markup(text: str) -> Html:
    """The part of Jira's markup that the desk writes: headings, lists, tables, links."""
    return join(_wiki_block(block) for block in text.split("\n\n") if block.strip())


def _wiki_block(block: str) -> Html:
    lines = block.split("\n")
    if block.startswith("h3. "):
        return tag("h3", _line(block.removeprefix("h3. ")))
    if block.startswith("* "):
        return tag("ul", [tag("li", _line(line.removeprefix("* "))) for line in lines])
    if block.startswith("|"):
        rows = [_row(line, "||", "th") if line.startswith("||") else _row(line, "|", "td")
                for line in lines]  # fmt: skip
        return tag("table", rows)
    return tag("p", _line(block))
