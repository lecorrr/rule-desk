"""Answers that the products give on a bad day. Whatever cannot be read for certain is no approval,
and nothing that is missing goes unsaid."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx
import pytest

from ruledesk.adapters.bitbucket import _COMMITS_KEPT, Bitbucket
from ruledesk.adapters.jira import Jira, Project
from ruledesk.adapters.rest import Rest
from ruledesk.core.change import Stage
from ruledesk.ports import RejectedError

APPROVED = {"id": "3", "name": "Погоджено"}
STATUSES = {Stage.APPROVAL: "Чекає погодження", Stage.APPROVED: "Погоджено"}


def rest(answer: Callable[[httpx.Request], Any]) -> Rest:
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=answer(request)))
    return Rest("It", "https://it.example", "secret", transport)


def jira(answer: Callable[[httpx.Request], Any]) -> Jira:
    return Jira(rest(answer), Project("RULE", STATUSES, "emergency", "Інцидент"))


def move(number: int, who: str | None = None, to: str = "3") -> dict[str, Any]:
    author = {} if who is None else {"author": {"name": who}}
    return {"id": str(number), "items": [{"field": "status", "to": to}], **author}


def issue(*histories: dict[str, Any], total: int | None = None) -> dict[str, Any]:
    return {
        "key": "RULE-1",
        "fields": {"status": APPROVED, "labels": []},
        "changelog": {"total": len(histories) if total is None else total, "histories": histories},
    }


@pytest.mark.parametrize(
    ("found", "who"),
    [
        (issue(move(7, "N.Shevchuk")), "n.shevchuk"),
        (issue(move(9, "N.Shevchuk"), move(7, "i.bondar")), "n.shevchuk"),
        (issue(), None),  # it was created or imported with this status
        (issue(move(7)), None),  # whoever did it is gone from Jira
        (issue(move(9), move(7, "N.Shevchuk")), None),
        (issue(move(7, "N.Shevchuk", to="2")), None),  # the issue is not where its history ends
    ],
)
def test_an_approval_has_a_name_behind_it(found: dict[str, Any], who: str | None) -> None:
    read = jira(lambda _: found).issue("RULE-1")
    assert read is not None
    assert (read.approval.login if read.approval else None) == who


def test_half_a_history_is_not_believed() -> None:
    with pytest.raises(RejectedError, match="RULE-1: got only a part of its history"):
        jira(lambda _: issue(move(7, "N.Shevchuk"), total=150)).issue("RULE-1")


def test_a_workflow_without_a_way_is_named() -> None:
    def answer(request: httpx.Request) -> Any:
        assert request.method == "GET", "nothing was moved"
        if request.url.path.endswith("/transitions"):
            return {"transitions": [{"id": "11", "to": {"name": "Відхилено"}}]}
        return {"fields": {"status": {"name": "Нова"}}}

    with pytest.raises(RejectedError, match="no way from «Нова» to «Чекає погодження»"):
        jira(answer).move("RULE-1", Stage.APPROVAL)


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
