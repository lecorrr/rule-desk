"""Answers of a product: some mean "later", others mean "no"."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from itertools import count

import httpx
import pytest

from ruledesk.adapters.rest import Rest
from ruledesk.ports import RejectedError, UnavailableError


def answering(answer: Callable[[httpx.Request], httpx.Response]) -> Rest:
    return Rest("Jira", "https://jira.example/", "secret", httpx.MockTransport(answer))


def test_a_question_carries_the_token_and_the_parameters() -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer secret"
        assert str(request.url) == "https://jira.example/rest?limit=1"
        return httpx.Response(200, json={"found": 1})

    assert answering(answer).get("/rest", limit=1) == {"found": 1}


@pytest.mark.parametrize("status", [429, 500, 502, 503])
def test_a_busy_server_is_out_of_reach(status: int) -> None:
    rest = answering(lambda _: httpx.Response(status, text="<html>"))
    with pytest.raises(UnavailableError, match=rf"^Jira: GET /rest: {status}"):
        rest.get("/rest")


@pytest.mark.parametrize("error", [httpx.ConnectError, httpx.ReadTimeout, httpx.ReadError])
def test_a_broken_connection_is_out_of_reach(error: type[httpx.TransportError]) -> None:
    def answer(_: httpx.Request) -> httpx.Response:
        raise error("gone")

    with pytest.raises(UnavailableError, match=f"{error.__name__}: gone"):
        answering(answer).get("/rest")


def test_a_login_page_is_out_of_reach() -> None:
    """A proxy that wants a login answers 200 with a page."""
    with pytest.raises(UnavailableError, match="no JSON"):
        answering(lambda _: httpx.Response(200, text="<html>Log in</html>")).get("/rest")


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ({"errors": [{"message": "The pull request is out of date"}]}, "out of date"),
        ({"errorMessages": ["Issue Does Not Exist"], "errors": {}}, "Issue Does Not Exist"),
        ({"errorMessages": [], "errors": {"summary": "is required"}}, "summary: is required"),
        ({"statusCode": 400, "message": "A page with this title exists"}, "this title exists"),
        (["something else"], "400"),
    ],
)
def test_a_refusal_says_why(body: object, expected: str) -> None:
    with pytest.raises(RejectedError, match=expected) as raised:
        answering(lambda _: httpx.Response(400, json=body)).call("POST", "/rest", {"a": 1})
    assert raised.value.status == 400


def test_a_token_does_not_follow_a_redirect() -> None:
    asked = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.host)
        return httpx.Response(302, headers={"Location": "https://elsewhere.example/"})

    with pytest.raises(RejectedError, match="302"):
        answering(answer).get("/rest")
    assert asked == ["jira.example"]


def test_only_what_is_not_there_is_none() -> None:
    assert answering(lambda _: httpx.Response(404)).find("/rest") is None
    with pytest.raises(RejectedError):
        answering(lambda _: httpx.Response(403)).find("/rest")


def test_nothing_is_a_valid_answer_to_a_change() -> None:
    assert answering(lambda _: httpx.Response(204)).call("DELETE", "/rest") is None


def test_an_answer_that_drips_in_is_given_up(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every piece comes in time, so no timeout of a single read would ever end this."""
    seconds = count()
    monkeypatch.setattr("ruledesk.adapters.rest.monotonic", lambda: next(seconds) * 10.0)

    def pieces() -> Iterator[bytes]:
        while True:
            yield b" "

    with pytest.raises(UnavailableError, match="no end of the answer within 60 s"):
        answering(lambda _: httpx.Response(200, content=pieces())).get("/rest")


def test_an_answer_without_an_end_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("ruledesk.adapters.rest._LARGEST_ANSWER", 10)
    with pytest.raises(RejectedError, match="over 10 bytes"):
        answering(lambda _: httpx.Response(200, text="[1, 2, 3, 4]")).get("/rest")
