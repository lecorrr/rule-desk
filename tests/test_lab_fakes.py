"""The fakes as people see them in a browser, and what a restart must not change."""

from __future__ import annotations

import socket

import pytest
from browser import Page
from hypothesis import given
from hypothesis import strategies as st

from lab.fakes.html import from_markdown, from_wiki_markup, tag
from lab.fakes.webhooks import WebhookQueue

TEXTS = st.text(st.sampled_from("аb <>&\"'/=[]()|*`_#-!:;\\\n\r\t"), max_size=30)


# --- text stays text


@given(TEXTS)
def test_text_becomes_no_markup(text: str) -> None:
    page = Page(tag("p", text, title=text))
    assert page.elements == ["p"]
    assert (page.text, page.attributes) == (text, {"title": text})


@given(TEXTS)
def test_comments_have_only_the_markup_of_their_product(text: str) -> None:
    ours = {"p", "h3", "ul", "li", "table", "tr", "th", "td", "a"}
    assert set(Page(from_wiki_markup(text)).elements) <= ours
    more = {"h1", "h2", "ol", "em", "strong", "s", "code", "pre", "img", "hr", "br", "blockquote"}
    assert set(Page(from_markdown(text)).elements) <= ours | more | {"thead", "tbody"}


# --- webhooks


def test_a_webhook_is_lost_when_too_many_wait(caplog: pytest.LogCaptureFixture) -> None:
    """Jira drops them too, and the desk has to live with that."""
    with socket.create_server(("127.0.0.1", 0)) as server:
        url = f"http://127.0.0.1:{server.getsockname()[1]}/"
        send = WebhookQueue(size=1)
        send(url, {}, b"1")
        with server.accept()[0]:  # it waits for the answer to the first
            send(url, {}, b"2")
            send(url, {}, b"3")
            assert caplog.messages == [f"webhook to {url} is lost: 1 are waiting already"]
    send.close()
