"""One repository of Bitbucket Data Center 10.2: pull requests, builds, reports and comments."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from lab.fakes.repository import MAIN, Commit, Files, Repository, now_ms
from lab.fakes.web import ApiError, Endpoint, Product, Request, Values
from lab.fakes.webhooks import Sender, discard

VERIFY_COMMITTER = "com.atlassian.bitbucket.server.bitbucket-bundled-hooks:verify-committer-hook"


@dataclass(slots=True)
class Comment:
    id: int
    author: str
    text: str
    version: int = 0


@dataclass(slots=True)
class PullRequest:
    id: int
    title: str
    author: str
    branch: str
    head: str
    base: str
    at: int
    state: str = "OPEN"
    version: int = 0
    reviews: dict[str, tuple[str, str]] = field(default_factory=dict)
    """Login to (status, the commit that was reviewed)."""
    activities: list[dict[str, Any]] = field(default_factory=list)
    """The latest first."""
    comments: dict[int, Comment] = field(default_factory=dict)
    merge_commit: str | None = None


class Bitbucket(Product):
    name = "Bitbucket"
    port = 7990
    stored = (
        *("git", "pull_requests", "builds", "reports", "annotations"),
        *("required_builds", "verifies_committers"),
    )

    def __init__(
        self,
        tokens: Values,
        project: str = "RULES",
        slug: str = "posting",
        sender: Sender = discard,
    ) -> None:
        super().__init__(tokens, sender)
        self.where = f"projects/{project}/repos/{slug}"
        self.git = Repository()
        self.pull_requests: dict[int, PullRequest] = {}
        self.builds: dict[str, dict[str, dict[str, Any]]] = {}
        """Commit to key to build."""
        self.reports: dict[tuple[str, str], dict[str, Any]] = {}
        """By commit and key, as the annotations of a report."""
        self.annotations: dict[tuple[str, str], list[dict[str, Any]]] = {}
        self.required_builds: list[dict[str, Any]] = []
        self.verifies_committers = False
        self._add_routes()

    def _add_routes(self) -> None:
        api = f"/rest/api/latest/{self.where}"
        for_everybody: tuple[tuple[str, str, Endpoint], ...] = ()
        for route in for_everybody:
            self.route(*route)
        required = f"/rest/required-builds/latest/{self.where}/condition"
        committers = f"{api}/settings/hooks/{re.escape(VERIFY_COMMITTER)}"
        for_admin: tuple[tuple[str, str, Endpoint], ...] = (
            ("GET", f"{required}s", lambda request: _page(request, self.required_builds)),
            ("GET", committers, lambda _: {"enabled": self.verifies_committers}),
        )
        for route in for_admin:
            self.route_for_admin(*route)

    def error_body(self, error: ApiError) -> Any:
        return {"errors": [{"context": None, "message": str(error), **error.details}]}

    # --- commits

    def commit(self, branch: str, files: Files, message: str, user: str, *parents: str) -> Commit:
        """Puts a commit with exactly these files on a branch."""
        is_new = branch not in self.git.branches
        commit = self.git.commit(branch, files, message, user, *parents)
        for pr in self.pull_requests.values():
            if pr.state == "OPEN" and branch in (pr.branch, MAIN):
                self._rescope(pr, user, is_new_branch=is_new)
        self.webhooks.send("repo:refs_changed", {"actor": self._user_json(user)})
        return commit

    def _rescope(self, pr: PullRequest, user: str, *, is_new_branch: bool) -> None:
        head, base = self.git.branches[pr.branch], self.git.branches[MAIN]
        hashes = {
            "fromHash": head, "previousFromHash": pr.head,
            "toHash": base, "previousToHash": pr.base,
        }  # fmt: skip
        has_moved, pr.head, pr.base = head != pr.head, head, base
        pr.version += 1
        self._add_activity(pr, "RESCOPED", user, **hashes)
        if has_moved and not is_new_branch:
            self._send_webhook("pr:from_ref_updated", pr, user)

    # --- pull requests

    def _add_activity(self, pr: PullRequest, action: str, user: str, **details: Any) -> None:
        activity = {"id": self.new_id(), "createdDate": now_ms(), "user": self._user_json(user)}
        pr.activities.insert(0, activity | {"action": action} | details)

    def _send_webhook(self, event: str, pr: PullRequest, user: str) -> None:
        actor = self._user_json(user)
        payload = {"eventKey": event, "actor": actor, "pullRequest": self._pr_json(pr)}
        self.webhooks.send(event, payload)

    # --- shapes

    def _user_json(self, login: str) -> dict[str, Any]:
        return {
            "name": login, "slug": login.casefold(), "id": self.logins.index(login) + 1,
            "displayName": login, "emailAddress": f"{login}@bank.example",
            "active": True, "type": "NORMAL",
        }  # fmt: skip

    def _participant_json(self, pr: PullRequest, login: str, role: str) -> dict[str, Any]:
        status, reviewed = pr.reviews.get(login, ("UNAPPROVED", ""))
        participant = {
            "user": self._user_json(login), "role": role,
            "approved": status == "APPROVED", "status": status,
        }  # fmt: skip
        return participant | ({"lastReviewedCommit": reviewed} if reviewed else {})

    def _pr_json(self, pr: PullRequest) -> dict[str, Any]:
        is_open = pr.state == "OPEN"
        return {
            "id": pr.id, "version": pr.version, "title": pr.title,
            "state": pr.state, "open": is_open, "closed": not is_open, "draft": False,
            "createdDate": pr.at, "updatedDate": now_ms(), "locked": False,
            "fromRef": _ref_json(pr.branch, pr.head), "toRef": _ref_json(MAIN, pr.base),
            "author": self._participant_json(pr, pr.author, "AUTHOR"),
            "reviewers": [self._participant_json(pr, login, "REVIEWER") for login in pr.reviews],
            "participants": [],
        }  # fmt: skip


def _ref_json(branch: str, commit: str) -> dict[str, Any]:
    name = branch.removeprefix("refs/heads/")
    return {"id": branch, "displayId": name, "latestCommit": commit, "type": "BRANCH"}


def _page(request: Request, values: Iterable[Any]) -> dict[str, Any]:
    found = list(values)
    start = int(request.query.get("start", 0))
    limit = min(int(request.query.get("limit", 25)), 1000)
    shown, is_last = found[start : start + limit], start + limit >= len(found)
    page = {"values": shown, "size": len(shown), "start": start, "limit": limit}
    return page | {"isLastPage": is_last, "nextPageStart": None if is_last else start + limit}
