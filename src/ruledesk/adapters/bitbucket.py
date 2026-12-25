"""One repository in Bitbucket Data Center. The desk's account needs to read it and nothing more:
builds, reports and comments are open to every reader.
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Iterator, Sequence
from typing import Any
from urllib.parse import quote

from ruledesk.adapters.rest import Rest
from ruledesk.core.flow import PullRequest
from ruledesk.core.inspecting import is_ours
from ruledesk.core.reading import Files
from ruledesk.ports import RejectedError

_PAGE_SIZE = 100
_MOST_PAGES = 100
_COMMITS_KEPT = 50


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
