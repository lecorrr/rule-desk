"""The fakes as people see them in a browser, and what a restart must not change."""

from __future__ import annotations

import socket
from collections.abc import Callable, Iterator
from pathlib import Path
from urllib.parse import urlsplit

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
HOSTILE = """<script>alert(1)</script> "><img src=x onerror=alert(1)> '&lt; {{7*7}} </textarea>"""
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


def test_what_people_write_shows_up_as_they_wrote_it(start: Callable[[], FakeProducts]) -> None:
    fakes = start()
    author = person("i.bondar", fakes)
    issue = author.open_issue(HOSTILE, HOSTILE, ("a<b>",))
    path = "lists/<i>.yaml"
    number = author.propose(f"{issue} {HOSTILE}", "b<b>", {path: HOSTILE})
    pages = Browser(fakes.all).everything()
    for page in pages.values():
        assert {"script", "img", "b<b>"}.isdisjoint(page.elements)
        assert "default-src 'none'" in page.policy, "no script would run anyway"
    shown = [address for address, page in pages.items() if HOSTILE in page.text]
    ends = {urlsplit(address).path.rpartition("/")[2] for address in shown}
    assert ends == {"", issue, str(number), "%3Ci%3E.yaml"}


# --- a button does what its person may do


def test_a_change_needs_nothing_but_a_browser(start: Callable[[], FakeProducts]) -> None:
    fakes = start()
    browser = Browser(fakes.all)
    bitbucket, jira, _ = sorted(browser.homes)
    browser.open(jira)
    browser.press("i.bondar")
    page = browser.press("Створити задачу", title="Підняти ліміт", text="Просить бізнес")
    assert page.url == f"{jira}browse/RULE-1"
    assert "Просить бізнес" in page.text

    browser.open(bitbucket)
    browser.follow("файли репозиторію")
    rules = browser.follow("rules.yaml").forms[-1].filled["content"]
    assert rules == fakes.bitbucket.files_at("main")["rules.yaml"]
    page = browser.press(
        "Запропонувати зміну",
        title="RULE-1 Підняти ліміт",
        branch="limit",
        content=rules.replace("\n", "\r\n") + "# ще рядок\r\n",
    )
    assert "№1 RULE-1 Підняти ліміт" in page.text
    assert [line for line in page.text.splitlines() if line.startswith("+")] == [
        "+++ b/rules.yaml",
        "+# ще рядок",
    ]

    browser.press("o.koval")
    assert "o.koval: погоджено" in browser.press("Погодити").text
    assert "злитий, автор i.bondar" in browser.press("Злити").text
    assert fakes.bitbucket.files_at("main")["rules.yaml"] == f"{rules}# ще рядок\n"


def test_nothing_happens_before_a_person_is_chosen(start: Callable[[], FakeProducts]) -> None:
    fakes = start()
    browser = Browser(fakes.all)
    browser.open(sorted(browser.homes)[1])
    assert "виберіть угорі, хто ви" in browser.press("Створити задачу", title="Щось").text
    assert browser.status == 409
    assert fakes.jira.issues == {}


def test_a_remark_is_shown_at_its_line_its_file_or_the_change(
    start: Callable[[], FakeProducts],
) -> None:
    fakes = start()
    code = fakes.bitbucket
    number = person("i.bondar", fakes).propose("Щось", "limit", {"rules.yaml": "rules: []\n"})
    report = (code.pull_requests[number].head, "rule-desk")
    code.reports[report] = {"title": "Перевірка"}
    code.annotations[report] = [
        {"path": "rules.yaml", "line": 3, "message": "не так"},
        {"path": "lists/a.yaml", "line": 0, "message": "зайвий"},
        {"message": "немає задачі"},
    ]
    browser = Browser(fakes.all)
    page = browser.open(f"{sorted(browser.homes)[0]}{code.where}/pull-requests/{number}")
    assert "Перевіркаrules.yaml:3 не такlists/a.yaml зайвийнемає задачі" in page.text


def test_the_products_link_to_the_ports_that_people_use(start: Callable[[], FakeProducts]) -> None:
    fakes = start()
    fakes.jira.public_port = 18080
    browser = Browser(fakes.all)
    links = browser.open(sorted(browser.homes)[0]).links
    assert links["Jira"] == "http://127.0.0.1:18080/"
    assert links["Bitbucket"] == "http://127.0.0.1:7990/"


def test_the_refusal_of_a_product_is_shown(start: Callable[[], FakeProducts]) -> None:
    fakes = start()
    number = person("i.bondar", fakes).propose("Щось", "limit", {"rules.yaml": "rules: []\n"})
    browser = Browser(fakes.all)
    browser.open(browser.homes[0])
    browser.press("i.bondar")
    browser.open(f"{sorted(browser.homes)[0]}{fakes.bitbucket.where}/pull-requests/{number}")
    page = browser.press("Погодити")
    assert browser.status == 409
    assert "Authors may not update their status" in page.text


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


def test_a_restart_forgets_nothing(start: Callable[[], FakeProducts]) -> None:
    fakes = start()
    author, reviewer = person("i.bondar", fakes), person("o.koval", fakes)
    issue = author.open_issue("Підняти ліміт")
    first, second = (
        author.propose(f"{issue} {branch}", branch, {f"lists/{branch}.yaml": "title: x\n"})
        for branch in ("one", "two")
    )
    reviewer.approve(first)
    reviewer.merge(first)
    reviewer.decline(second)
    fakes.confluence.add("Нова", "<p>так</p>", "rule-desk")
    fakes.confluence.on_change()
    before = {url: page.text for url, page in Browser(fakes.all).everything().items()}

    again = start()
    after = {url: page.text for url, page in Browser(again.all).everything().items()}
    assert after == before
    assert len(after) > 10
    later = person("i.bondar", again)
    assert later.open_issue("Ще одна") == "RULE-2"
    assert later.propose("Ще одна", "three", {"rules.yaml": "rules: []\n"}) > second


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
