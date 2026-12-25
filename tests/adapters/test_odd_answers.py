"""Answers that the products give on a bad day. Whatever cannot be read for certain is no approval,
and nothing that is missing goes unsaid."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx
import pytest

from ruledesk.adapters.bitbucket import _COMMITS_KEPT, Bitbucket
from ruledesk.adapters.rest import Rest
from ruledesk.ports import RejectedError


def rest(answer: Callable[[httpx.Request], Any]) -> Rest:
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=answer(request)))
    return Rest("It", "https://it.example", "secret", transport)


def bitbucket(answer: Callable[[httpx.Request], Any]) -> Bitbucket:
    return Bitbucket(rest(answer), "RULES", "posting", main_branch="main")


def test_a_list_without_an_end_is_given_up() -> None:
    endless = {"values": [], "isLastPage": False, "nextPageStart": 0}
    with pytest.raises(RejectedError, match=r"more than \d+ pages"):
        list(bitbucket(lambda _: endless).open_pull_requests())


def test_a_merge_without_a_commit_is_not_guessed() -> None:
    """Nobody can tell which rules it brought."""
    last = {"isLastPage": True}
    person = {"user": {"name": "i.bondar"}}

    def answer(request: httpx.Request) -> Any:
        if request.url.path.endswith("/activities"):
            return last | {"values": [{"action": "MERGED", "user": person["user"]}]}
        if request.url.path.endswith("/commits"):
            return last | {"values": [{"id": "b" * 40, "committer": person["user"]}]}
        return {
            "id": 7, "title": "RULE-1", "state": "MERGED", "author": person, "reviewers": [],
            "fromRef": {"latestCommit": "a" * 40}, "toRef": {"latestCommit": "b" * 40},
        }  # fmt: skip

    with pytest.raises(RejectedError, match="7 is merged, and Bitbucket has no commit"):
        bitbucket(answer).pull_request(7)


def test_a_commit_that_was_read_long_ago_is_read_again() -> None:
    asked: list[str] = []

    def answer(request: httpx.Request) -> Any:
        commit = request.url.params["at"]
        asked.append(commit)
        if request.url.path.endswith("/files"):
            return {"values": ["rules.yaml"], "isLastPage": True}
        return f"rules of {commit}"

    host = bitbucket(answer)
    commits = [f"commit {number}" for number in range(_COMMITS_KEPT + 1)]
    first, last = commits[0], commits[-1]
    for commit in (*commits, last, first):
        assert host.files(commit) == {"rules.yaml": f'"rules of {commit}"'}
    assert (asked.count(last), asked.count(first)) == (2, 4), "only the first was forgotten"
