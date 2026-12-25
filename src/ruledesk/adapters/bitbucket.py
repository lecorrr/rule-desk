"""One repository in Bitbucket Data Center. The desk's account needs to read it and nothing more:
builds, reports and comments are open to every reader.
"""

from __future__ import annotations

import re
from collections import OrderedDict
from collections.abc import Iterator, Sequence
from itertools import cycle
from typing import Any
from urllib.parse import quote

from ruledesk.adapters.rest import Rest
from ruledesk.core.flow import PullRequest
from ruledesk.core.inspecting import is_ours
from ruledesk.core.reading import Files, Problem
from ruledesk.core.text import (
    Block,
    Blocks,
    Bullets,
    Heading,
    Line,
    Link,
    Paragraph,
    Table,
    one_line,
)
from ruledesk.ports import Build, RejectedError, Report

REPORT = "rule-desk"
_MARK = f"[//]: # ({REPORT})"
"""A definition that nothing refers to: Markdown shows nothing for it."""
_PAGE_SIZE = 100
_MOST_PAGES = 100
_COMMITS_KEPT = 50
_MOST_ANNOTATIONS = 900  # Bitbucket takes a thousand
_NOT_ALLOWED = (401, 403)


class Bitbucket:
    def __init__(self, rest: Rest, project: str, repository: str, main_branch: str) -> None:
        self._rest = rest
        self._where = f"projects/{quote(project, safe='')}/repos/{quote(repository, safe='')}"
        self._api = f"/rest/api/latest/{self._where}"
        self._main = f"refs/heads/{main_branch}"
        self._files: OrderedDict[str, Files] = OrderedDict()

    # --- reading

    def main(self) -> str:
        found = self._rest.get(f"{self._api}/commits", until=self._main, limit=1)
        return str(found["values"][0]["id"])

    def open_pull_requests(self) -> list[int]:
        found = self._pages(
            f"{self._api}/pull-requests", state="OPEN", direction="INCOMING", at=self._main
        )
        return sorted(int(one["id"]) for one in found)

    def pull_request(self, number: int) -> PullRequest | None:
        where = f"{self._api}/pull-requests/{number}"
        # The other way round, a merge between the two answers would show an open pull request next
        # to a main branch that has its merge already, as if somebody else had moved it.
        main = self.main()
        found = self._rest.find(where)
        if found is None:
            return None
        head = found["fromRef"]["latestCommit"]
        activities = list(self._pages(f"{where}/activities"))
        commits = self._pages(f"{where}/commits")
        author = _login(found["author"]["user"])
        merges = [
            a["commit"]["id"] for a in activities if a["action"] == "MERGED" and "commit" in a
        ]
        if found["state"] == "MERGED" and not merges:
            raise RejectedError(
                f"pull request {number} is merged, and Bitbucket has no commit", 409
            )
        return PullRequest(
            id=number,
            title=found["title"],
            author=author,
            authors=frozenset({author, *_committers(commits), *_pushers(activities)}),
            head=head,
            main=main,
            goes_to_main=found["toRef"]["id"] == self._main,
            is_open=found["state"] == "OPEN",
            merge_commit=merges[0] if merges else None,
            approved_by=frozenset(
                _login(one["user"])
                for one in (*found["reviewers"], *found["participants"])
                if one["status"] == "APPROVED" and one.get("lastReviewedCommit") == head
            ),
        )

    def files(self, commit: str) -> Files:
        """What the desk reads of a repository. A commit never changes, so it is read once."""
        if commit not in self._files:
            lists = self._pages(f"{self._api}/files", at=commit)
            paths = sorted(path for path in lists if is_ours(path))
            self._files[commit] = {path: self._raw(path, commit) for path in paths}
            if len(self._files) > _COMMITS_KEPT:
                self._files.popitem(last=False)
        return self._files[commit]

    def _raw(self, path: str, commit: str) -> str:
        return self._rest.text("GET", f"{self._api}/raw/{quote(path)}", at=commit)

    def contains(self, commit: str, older: str) -> bool:
        missing = self._rest.get(f"{self._api}/commits", since=commit, until=older, limit=1)
        return not missing["values"]

    def _pages(self, path: str, **params: Any) -> Iterator[Any]:
        start = 0
        for _ in range(_MOST_PAGES):
            page = self._rest.get(path, start=start, limit=_PAGE_SIZE, **params)
            yield from page["values"]
            if page["isLastPage"]:
                return
            start = page["nextPageStart"]
        raise RejectedError(f"Bitbucket: {path}: more than {_MOST_PAGES} pages", 413)

    # --- writing

    def show_builds(self, commit: str, builds: Sequence[Build]) -> None:
        for build in builds:
            body = {
                "key": build.key,
                "parent": build.key,  # required builds are named by their parent
                "name": build.name,
                "state": build.state.value,
                "description": build.description[:255],
                "url": build.url,
            }
            self._rest.call("POST", f"{self._api}/commits/{commit}/builds", body)

    def show_report(self, commit: str, report: Report) -> None:
        where = f"/rest/insights/latest/{self._where}/commits/{commit}/reports/{REPORT}"
        body = {
            "title": report.title,
            "details": report.details[:2000],
            "result": "PASS" if report.passed else "FAIL",
            "reporter": "rule-desk",
            "link": report.url,
            "data": [
                {"title": title, "type": "TEXT", "value": value}
                for title, value in report.facts[:6]
            ],
        }
        self._rest.call("PUT", where, body)
        self._rest.call("DELETE", f"{where}/annotations")
        annotations = [
            *(_annotation(one, "HIGH", "BUG") for one in report.problems),
            *(_annotation(one, "LOW", "CODE_SMELL") for one in report.remarks),
        ][:_MOST_ANNOTATIONS]
        if annotations:
            self._rest.call("POST", f"{where}/annotations", {"annotations": annotations})

    def comment(self, number: int, blocks: Blocks, known: int | None) -> int:
        where = f"{self._api}/pull-requests/{number}"
        text = f"{markdown(blocks)}\n\n{_MARK}"
        found = self._comment(where, known)
        if found is not None and (found["text"] == text or self._rewrite(where, found, text)):
            return int(found["id"])
        return int(self._rest.call("POST", f"{where}/comments", {"text": text})["id"])

    def _rewrite(self, where: str, comment: Any, text: str) -> bool:
        """Not possible with a comment of somebody else, who copied the mark along with the text."""
        body = {"text": text, "version": comment["version"]}
        try:
            self._rest.call("PUT", f"{where}/comments/{comment['id']}", body)
        except RejectedError as error:
            if error.status not in _NOT_ALLOWED:
                raise
            return False
        return True

    def _comment(self, where: str, known: int | None) -> Any | None:
        if known is not None:
            found = self._rest.find(f"{where}/comments/{known}")
            if found is not None:
                return found
        # Deleted, or written by a desk that was killed before it could remember the number.
        for activity in self._pages(f"{where}/activities"):
            if activity["action"] == "COMMENTED" and _MARK in activity["comment"]["text"]:
                return activity["comment"]
        return None


def _login(user: dict[str, Any]) -> str:
    return str(user["name"]).casefold()


def _committers(commits: Iterator[Any]) -> Iterator[str]:
    """Bitbucket knows a person by the address in the commit. The names of others are only text, and
    cannot say who may not approve. That is what `Verify Committer` is for, see the README."""
    for commit in commits:
        yield from (_login(who) for who in (commit["author"], commit["committer"]) if "slug" in who)


def _pushers(activities: Sequence[Any]) -> Iterator[str]:
    for activity in activities:
        if (
            activity["action"] == "RESCOPED"
            and activity["fromHash"] != activity["previousFromHash"]
        ):
            yield _login(activity["user"])


def _annotation(problem: Problem, severity: str, kind: str) -> dict[str, Any]:
    found = {"message": problem.text[:2000], "severity": severity, "type": kind}
    if not problem.path:
        return found  # Bitbucket shows it on the pull request as a whole
    return found | {"path": problem.path, "line": problem.line}  # 0 is the file, for Bitbucket too


# --- Markdown

_SPECIAL = re.compile(r"([\\`*_{}\[\]<>~&|@#])")
_START = re.compile(r"^(\s*)(\d*)([-+=.)])")


def _escaped(text: str) -> str:
    marked = _SPECIAL.sub(r"\\\1", one_line(text))
    return _START.sub(r"\1\2\\\3", marked)


def _line(line: Line) -> str:
    if isinstance(line, Link):
        return f"[{_escaped(line.text)}](<{line.url.replace('>', '%3E').replace('<', '%3C')}>)"
    return _escaped(line)


def _block(block: Block, bullet: str) -> str:
    """Four spaces at the start of anything would make it code, so nothing starts with a space."""
    match block:
        case Heading():
            return f"### {_escaped(block.text)}"
        case Paragraph():
            return "".join(map(_line, block.lines)).lstrip()
        case Bullets():
            return "\n".join(f"{bullet} {_line(item).lstrip()}" for item in block.items)
        case Table():
            rows = [
                [_escaped(name) for name in block.header],
                ["---"] * len(block.header),
                *([_line(cell) for cell in row] for row in block.rows),
            ]
            return "\n".join(f"| {' | '.join(cell or ' ' for cell in row)} |" for row in rows)


def markdown(blocks: Blocks) -> str:
    # Neighbours get different bullets, or two lists in a row would become one.
    bullets = cycle("*-")
    return "\n\n".join(_block(*pair) for pair in zip(blocks, bullets, strict=False))
