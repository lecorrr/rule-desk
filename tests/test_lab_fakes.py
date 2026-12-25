"""The fakes as people see them in a browser, and what a restart must not change."""

from __future__ import annotations

import socket
from collections.abc import Callable, Iterator
from pathlib import Path

import httpx
import pytest
from browser import Browser, Page
from hypothesis import given
from hypothesis import strategies as st

from lab.fakes.__main__ import FakeProducts
from lab.fakes.confluence import HOME
from lab.fakes.html import from_markdown, from_wiki_markup, tag
from lab.fakes.web import InProcessTransport
from lab.fakes.webhooks import WebhookQueue
from lab.people import Person, Site, Workspace

TOKENS = {name: f"token of {name}" for name in ("rule-desk", "admin", "i.bondar", "o.koval")}
TEXTS = st.text(st.sampled_from("аb <>&\"'/=[]()|*`_#-!:;\\\n\r\t"), max_size=30)


@pytest.fixture
def start(tmp_path: Path) -> Iterator[Callable[[], FakeProducts]]:
    """Every call is a start of the program, with the same files."""
    started: list[FakeProducts] = []

    def start_again() -> FakeProducts:
        started.append(FakeProducts(TOKENS, tmp_path / "state" / "fakes"))
        return started[-1]

    yield start_again
    for products in started:
        products.close()


def person(login: str, fakes: FakeProducts) -> Person:
    jira, bitbucket, wiki = (Site(f"http://{p.name}", InProcessTransport(p)) for p in fakes.all)
    return Person(login, TOKENS[login], Workspace(jira, bitbucket, wiki))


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


# --- a button does what its person may do


def test_nothing_happens_before_a_person_is_chosen(start: Callable[[], FakeProducts]) -> None:
    fakes = start()
    browser = Browser(fakes.all)
    browser.open(sorted(browser.homes)[1])
    assert "виберіть угорі, хто ви" in browser.press("Створити задачу", title="Щось").text
    assert browser.status == 409
    assert fakes.jira.issues == {}


@pytest.mark.parametrize(
    "back",
    [
        *("https://evil.example/", "//evil.example/", "/\\evil.example/", "/\t/evil.example/"),
        *("javascript:alert(1)", "evil", "/x\r\nLocation: https://evil.example/", ""),
    ],
)
def test_the_choice_of_a_person_redirects_to_this_product_only(
    start: Callable[[], FakeProducts], back: str
) -> None:
    client = httpx.Client(transport=InProcessTransport(start().jira), base_url="http://jira")
    answer = client.post("/user", data={"user": "admin; Domain=evil\r\nX: y", "back": back})
    location = answer.headers["Location"]
    assert location.startswith("/")
    assert not location.startswith(("//", "/\\"))
    assert location.isprintable()
    assert answer.headers["Set-Cookie"] == (
        "user=admin%3B%20Domain%3Devil%0D%0AX%3A%20y; Path=/; HttpOnly; SameSite=Strict"
    )


# --- a restart


def test_a_crash_while_it_was_saving_costs_nothing(
    start: Callable[[], FakeProducts], tmp_path: Path
) -> None:
    person("i.bondar", start()).open_issue("Підняти ліміт")
    (tmp_path / "state" / "fakes" / "jira.new").write_bytes(b"half of")
    assert list(start().jira.issues) == ["RULE-1"]


def test_a_crash_during_the_very_first_start_costs_nothing(
    start: Callable[[], FakeProducts], tmp_path: Path
) -> None:
    """It fills three products one after another, so a crash can leave one of them without files."""
    start()
    (tmp_path / "state" / "fakes" / "confluence").unlink()
    fakes = start()
    assert fakes.bitbucket.files_at("main")
    assert fakes.confluence.find(HOME) is not None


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
