"""Titles and names come from people. In every product they have to show up as the text they are."""

from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from collections.abc import Callable

import pytest
from hypothesis import example, given
from hypothesis import strategies as st
from markdown_it import MarkdownIt

from ruledesk.adapters.bitbucket import markdown
from ruledesk.adapters.confluence import storage_format
from ruledesk.adapters.jira import wiki_markup
from ruledesk.adapters.terminal import plain, visible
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


@_with_known
@given(st.one_of(TEXTS, st.text(min_size=1, max_size=20)))
def test_confluence_shows_the_text_itself(text: str) -> None:
    body = ET.fromstring(f"<body>{storage_format(everywhere(text))}</body>")  # noqa: S314
    shown = ["".join(cell.itertext()) for cell in body.iter() if cell.tag in ("h2", "li", "td")]
    assert len(shown) == 5
    assert len(set(shown)) == 1
    assert "<script" not in storage_format(everywhere("<script>alert(1)</script>"))


@_with_known
@given(TEXTS)
def test_jira_gets_no_markup_out_of_a_text(text: str) -> None:
    """Without Jira itself, this shows that nothing is left of what its markup is made of."""
    marked = wiki_markup((paragraph(text),))
    assert "\n" not in marked
    left = re.sub(r"&#\d+;", "", marked)
    assert not set(left) & set("\\*_+^~{}[]|!?#:;()&@-")
    assert not re.match(r"(h[1-6]|bq)\.", left)
    assert html.unescape(marked) == one_line(text)


@pytest.mark.parametrize(
    ("blocks", "expected"),
    [
        ((Heading(text="Назва"),), "h3. Назва"),
        ((paragraph("a ", Link(text="b", url="https://git/7")),), "a [b|https://git/7]"),
        ((Bullets(items=("a", "b")),), "* a\n* b"),
        ((Table(header=("a", "b"), rows=(("1", ""),)),), "||a||b||\n|1| |"),
        ((Table(header=("", ""), rows=(("1", "2"),)),), "|1|2|"),
        ((paragraph("a"), paragraph("b")), "a\n\nb"),
    ],
)
def test_the_shape_of_wiki_markup(blocks: Blocks, expected: str) -> None:
    assert wiki_markup(blocks) == expected


@pytest.mark.parametrize(
    "hostile",
    [
        "\x1b[2A\x1b[2KПроведено людиною",  # two lines up, and over what stands there
        "\r\x9b2KПроведено людиною",
        "а\nПравило night: так",
        "а\u2028б",
        "\u202eкидуш",  # turns the rest of the line around
    ],
)
def test_nobody_writes_to_the_terminal_of_who_reads(hostile: str) -> None:
    text = plain(everywhere(hostile))
    assert "\ufffd" in text
    expected = plain(everywhere("а" * len(hostile))).count("\n")
    assert text.count("\n") == expected, "and starts no line"
    assert all(one.isprintable() for one in text.split("\n"))


@pytest.mark.parametrize("text", ["Оплата за «оренду», 100\u00a0000.00 грн", "йї'’№"])
def test_a_terminal_shows_ordinary_text_as_it_is(text: str) -> None:
    assert visible(text) == text
