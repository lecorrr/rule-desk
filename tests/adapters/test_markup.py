"""Titles and names come from people. In every product they have to show up as the text they are."""

from __future__ import annotations

import html
import re
from collections.abc import Callable

from hypothesis import example, given
from hypothesis import strategies as st
from markdown_it import MarkdownIt

from ruledesk.adapters.bitbucket import markdown
from ruledesk.core.text import Blocks, Bullets, Heading, Link, Table, one_line, paragraph

# Letters, everything that means something to one of the products, and ends of lines.
_HOSTILE = "аб 1xD\u00a0" + "\\`*_{}[]()#+-.!|<>~&@:;^?=%\"'/$\n\r\t\u2028"
TEXTS = st.text(st.sampled_from(_HOSTILE), min_size=1, max_size=25).filter(lambda t: t.strip())
KNOWN = (
    *("# h", "- x", "1. x", "+ x", "1) x", "a | b", "[a](b)", "<b>x</b>", "&amp;", "@admin"),
    *("~~a~~", "h1. x", "{code}", "[~admin]", "!a.png!", "bq. x", "\\\\", "(!)", ":D", "x\n---"),
    *("a\\", "|", "`", "    x", "#", "=", "1.", "1 #", "\t\t<"),
)


def seen(text: str) -> str:
    """Text as a person sees it, where one space is as good as several."""
    return re.sub(r"[ \t]+", " ", one_line(text)).strip()


def everywhere(text: str) -> Blocks:
    return (
        Heading(text=text),
        paragraph("Тут: ", text, "."),
        Bullets(items=(text, Link(text=text, url="https://git/7"))),
        Table(header=("а", text), rows=((text, Link(text=text, url="https://git/8")),)),
    )


def _with_known[F: Callable[..., None]](test: F) -> F:
    for text in KNOWN:
        test = example(text)(test)
    return test


@_with_known
@given(TEXTS)
def test_bitbucket_shows_the_text_itself(text: str) -> None:
    page = (
        MarkdownIt("commonmark")
        .enable(["table", "strikethrough"])
        .render(markdown(everywhere(text)))
    )
    cells = [
        seen(html.unescape(re.sub(r"<[^>]+>", "", cell)))
        for cell in re.findall(r"<(?:h3|p|li|th|td)>(.*?)</(?:h3|p|li|th|td)>", page, re.S)
    ]
    once = seen(text)
    assert cells == [once, seen(f"Тут: {text}."), once, once, "а", once, once, once], page
    assert re.findall(r'href="([^"]+)"', page) == ["https://git/7", "https://git/8"]


def test_two_lists_in_a_row_stay_two_in_bitbucket() -> None:
    page = MarkdownIt("commonmark").render(
        markdown((Bullets(items=("a", "b")), Bullets(items=("c",))))
    )
    assert re.findall(r"<ul>|<li>(.*?)</li>", page) == ["", "a", "b", "", "c"]
