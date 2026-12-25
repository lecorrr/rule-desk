"""One repository of Bitbucket Data Center 10.2: pull requests, builds, reports and comments."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from lab.fakes.repository import MAIN, Commit, ConflictError, Files, Repository, now_ms, ref_json
from lab.fakes.web import ApiError, Endpoint, Product, Request, Response, Values
from lab.fakes.webhooks import Sender, Webhook, discard

VERIFY_COMMITTER = "com.atlassian.bitbucket.server.bitbucket-bundled-hooks:verify-committer-hook"
_VETO = "com.atlassian.bitbucket.pull.PullRequestMergeVetoedException"
_OUT_OF_DATE = "com.atlassian.bitbucket.pull.PullRequestOutOfDateException"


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
    target: str = MAIN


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
        pr = rf"{api}/pull-requests/(?P<number>\d+)"
        comment = rf"{pr}/comments/(?P<comment>\d+)"
        report = (
            rf"/rest/insights/latest/{self.where}/commits/(?P<commit>\w+)/reports/(?P<key>[^/]+)"
        )
        for_everybody: tuple[tuple[str, str, Endpoint], ...] = (
            ("GET", f"{api}/commits", self._list_commits),
            ("POST", rf"{api}/commits/(?P<commit>\w+)/builds", self._add_build),
            ("GET", rf"{api}/commits/(?P<commit>\w+)/builds", self._get_build),
            ("GET", f"{api}/files", self._list_files),
            ("GET", rf"{api}/raw/(?P<path>.+)", self._get_file),
            ("PUT", rf"{api}/browse/(?P<path>.+)", self._put_file),
            ("GET", f"{api}/pull-requests", self._list_pull_requests),
            ("POST", f"{api}/pull-requests", self._open),
            ("GET", pr, lambda _, number: self._pr_json(self.pull_request(number))),
            ("PUT", pr, self._rename),
            ("DELETE", pr, self._delete),
            ("GET", f"{pr}/commits", self._list_commits_of),
            ("GET", f"{pr}/activities", self._list_activities),
            ("PUT", rf"{pr}/participants/(?P<slug>[^/]+)", self._review),
            ("POST", f"{pr}/merge", self._merge),
            ("POST", f"{pr}/decline", self._decline),
            ("POST", f"{pr}/reopen", self._reopen),
            ("POST", f"{pr}/comments", self._add_comment),
            ("GET", comment, self._get_comment),
            ("PUT", comment, self._change_comment),
            ("DELETE", comment, self._delete_comment),
            ("PUT", report, self._put_report),
            ("GET", report, self._get_report),
            ("DELETE", f"{report}/annotations", self._clear_annotations),
            ("POST", f"{report}/annotations", self._add_annotations),
            ("GET", f"{report}/annotations", self._get_annotations),
        )
        for route in for_everybody:
            self.route(*route)
        required = f"/rest/required-builds/latest/{self.where}/condition"
        committers = f"{api}/settings/hooks/{re.escape(VERIFY_COMMITTER)}"
        for_admin: tuple[tuple[str, str, Endpoint], ...] = (
            ("GET", f"{api}/webhooks", self._list_webhooks),
            ("POST", f"{api}/webhooks", self._put_webhook),
            ("PUT", rf"{api}/webhooks/(?P<number>\d+)", self._put_webhook),
            ("GET", f"{required}s", lambda request: _page(request, self.required_builds)),
            ("POST", required, self._require_builds),
            ("GET", committers, lambda _: {"enabled": self.verifies_committers}),
            ("PUT", f"{committers}/enabled", self._verify_committers),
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
            if pr.state == "OPEN" and branch in (pr.branch, pr.target):
                self._rescope(pr, user, is_new_branch=is_new)
        self.webhooks.send("repo:refs_changed", {"actor": self._user_json(user)})
        return commit

    def _rescope(self, pr: PullRequest, user: str, *, is_new_branch: bool) -> None:
        head, base = self.git.branches[pr.branch], self.git.branches[pr.target]
        hashes = {
            "fromHash": head, "previousFromHash": pr.head,
            "toHash": base, "previousToHash": pr.base,
        }  # fmt: skip
        has_moved, pr.head, pr.base = head != pr.head, head, base
        pr.version += 1
        self._add_activity(pr, "RESCOPED", user, **hashes)
        if has_moved and not is_new_branch:
            self._send_webhook("pr:from_ref_updated", pr, user)

    def _resolve(self, name: str) -> str:
        commit = self.git.find(name)
        if commit is None:
            raise ApiError(404, f"Commit '{name}' does not exist in this repository.")
        return commit

    def files_at(self, name: str) -> Files:
        """The files at a branch or a commit."""
        return self.git.commits[self._resolve(name)].files

    def _list_commits(self, request: Request) -> Any:
        until = self._resolve(request.query.get("until", MAIN))
        since = request.query.get("since")
        return self._commits_page(request, self.git.log(until, since and self._resolve(since)))

    def _commits_page(self, request: Request, commits: Iterable[str]) -> Any:
        return _page(request, [self._commit_json(self.git.commits[commit]) for commit in commits])

    def _list_files(self, request: Request) -> Any:
        return _page(request, sorted(self.files_at(request.query["at"])))

    def _get_file(self, request: Request, path: str) -> Response:
        files = self.files_at(request.query["at"])
        if path not in files:
            raise ApiError(404, f'The path "{path}" does not exist at this revision')
        return Response(files[path], content_type="text/plain")

    def _put_file(self, request: Request, path: str) -> Any:
        """The way to commit over REST: one file at a time. `sourceBranch` starts a new branch."""
        form = request.form()
        branch = f"refs/heads/{form['branch'].removeprefix('refs/heads/')}"
        start = self._resolve(form.get("sourceBranch") or branch)
        if form.get("sourceBranch") and branch in self.git.branches:
            raise ApiError(409, f"The branch {branch} exists already")
        before = self.git.commits[start].files
        files = {**before, path: form["content"]}
        if files == before:
            raise ApiError(409, "The file was not changed")
        return self._commit_json(self.commit(branch, files, form["message"], request.user, start))

    # --- pull requests

    def pull_request(self, number: str) -> PullRequest:
        if int(number) not in self.pull_requests:
            raise ApiError(404, f"Pull request {number} does not exist in this repository.")
        return self.pull_requests[int(number)]

    def _add_activity(self, pr: PullRequest, action: str, user: str, **details: Any) -> None:
        activity = {"id": self.new_id(), "createdDate": now_ms(), "user": self._user_json(user)}
        pr.activities.insert(0, activity | {"action": action} | details)

    def _send_webhook(self, event: str, pr: PullRequest, user: str) -> None:
        actor = self._user_json(user)
        payload = {"eventKey": event, "actor": actor, "pullRequest": self._pr_json(pr)}
        self.webhooks.send(event, payload)

    def _list_pull_requests(self, request: Request) -> Any:
        state, target = request.query.get("state", "OPEN"), request.query.get("at")
        found = [
            pr
            for pr in self.pull_requests.values()
            if state in (pr.state, "ALL") and target in (pr.target, None)
        ]
        return _page(request, map(self._pr_json, reversed(found)))

    def _open(self, request: Request) -> Any:
        body = request.json()
        branch, target = body["fromRef"]["id"], body["toRef"]["id"]
        head, base = self._resolve(branch), self._resolve(target)
        if any(pr.state == "OPEN" and pr.branch == branch for pr in self.pull_requests.values()):
            raise ApiError(409, "Only one pull request may be open for a given source branch")
        if not self.git.log(head, since=base):
            raise ApiError(409, f"{target} is already up-to-date with branch {branch}")
        number = max(self.pull_requests, default=0) + 1
        pr = PullRequest(number, body["title"], request.user, branch, head, base, now_ms())
        pr.target = target
        for reviewer in body.get("reviewers", ()):
            pr.reviews[reviewer["user"]["name"]] = ("UNAPPROVED", "")
        self.pull_requests[number] = pr
        self._add_activity(pr, "OPENED", request.user)
        self._send_webhook("pr:opened", pr, request.user)
        return Response(self._pr_json(pr), 201)

    def _rename(self, request: Request, number: str) -> Any:
        pr, body = self.pull_request(number), request.json()
        _require_version(pr, body.get("version"))
        pr.title = body.get("title", pr.title)
        pr.target = body.get("toRef", {}).get("id", pr.target)
        pr.version += 1
        self._send_webhook("pr:modified", pr, request.user)
        return self._pr_json(pr)

    def _delete(self, request: Request, number: str) -> Response:
        pr = self.pull_request(number)
        _require_version(pr, request.json()["version"])
        if request.user != pr.author:
            raise ApiError(403, "Only the author may delete a pull request")
        del self.pull_requests[pr.id]
        self._send_webhook("pr:deleted", pr, request.user)
        return Response(status=204)

    def _list_commits_of(self, request: Request, number: str) -> Any:
        pr = self.pull_request(number)
        # After a merge the main branch has them all, so what counts is the branch as it was then.
        main = self.git.commits[pr.merge_commit].parents[0] if pr.merge_commit else pr.base
        return self._commits_page(request, self.git.log(pr.head, since=main))

    def _list_activities(self, request: Request, number: str) -> Any:
        return _page(request, self.pull_request(number).activities)

    def _review(self, request: Request, number: str, slug: str) -> Any:
        pr, status = self.pull_request(number), request.json()["status"]
        if slug != request.user.casefold():
            raise ApiError(403, "You may only change your own status")
        if request.user == pr.author:
            raise ApiError(409, "Authors may not update their status")
        pr.reviews[request.user] = (status, pr.head)
        event = {"APPROVED": "approved", "UNAPPROVED": "unapproved"}.get(status, "needs_work")
        action = "APPROVED" if status == "APPROVED" else "UNAPPROVED"
        self._add_activity(pr, action, request.user)
        self._send_webhook(f"pr:reviewer:{event}", pr, request.user)
        return self._participant_json(pr, request.user, "REVIEWER")

    def missing_builds(self, pr: PullRequest) -> list[str]:
        """The required builds that have not passed yet."""
        builds = self.builds.get(pr.head, {})
        required = [key for rule in self.required_builds for key in rule["buildParentKeys"]]
        return [key for key in required if builds.get(key, {}).get("state") != "SUCCESSFUL"]

    def _merge(self, request: Request, number: str) -> Any:
        pr = self.pull_request(number)
        _require_version(pr, request.query.get("version"))
        if missing := self.missing_builds(pr):
            vetoes = [{"summaryMessage": f"Not all required builds are successful: {missing}"}]
            raise ApiError(409, "A merge was vetoed", exceptionName=_VETO, vetoes=vetoes)
        return self._pr_json(self.merge(pr, request.user))

    def merge(self, pr: PullRequest, user: str) -> PullRequest:
        base = self.git.branches[pr.target]
        try:
            files = self.git.merge(pr.head, base)
        except ConflictError as error:
            text = f"The pull request has a conflict in {error}"
            raise ApiError(409, text, conflicted=True) from error
        pr.state = "MERGED"
        title = f"Merge pull request #{pr.id}: {pr.title}"
        commit = self.commit(pr.target, files, title, user, base, pr.head)
        pr.merge_commit = commit.id
        pr.version += 1
        about = {"id": commit.id, "displayId": commit.id[:11]}
        self._add_activity(pr, "MERGED", user, commit=about)
        self._send_webhook("pr:merged", pr, user)
        return pr

    def _decline(self, request: Request, number: str) -> Any:
        pr = self.pull_request(number)
        _require_version(pr, request.query.get("version"))
        pr.state = "DECLINED"
        pr.version += 1
        self._add_activity(pr, "DECLINED", request.user)
        self._send_webhook("pr:declined", pr, request.user)
        return self._pr_json(pr)

    def _reopen(self, request: Request, number: str) -> Any:
        """No webhook: Bitbucket has none for this."""
        pr = self.pull_request(number)
        _require_version(pr, request.query.get("version"), state="DECLINED")
        pr.state, pr.head = "OPEN", self.git.branches[pr.branch]
        pr.version += 1
        self._add_activity(pr, "REOPENED", request.user)
        return self._pr_json(pr)

    # --- comments

    def _add_comment(self, request: Request, number: str) -> Any:
        pr = self.pull_request(number)
        comment = Comment(self.new_id(), request.user, _comment_text(request))
        pr.comments[comment.id] = comment
        self._add_activity(pr, "COMMENTED", request.user, comment=self._comment_json(comment))
        return Response(self._comment_json(comment), 201)

    def _comment(self, number: str, comment: str) -> tuple[PullRequest, Comment]:
        pr = self.pull_request(number)
        if int(comment) not in pr.comments:
            raise ApiError(404, "The comment does not exist")
        return pr, pr.comments[int(comment)]

    def _get_comment(self, _: Request, number: str, comment: str) -> Any:
        return self._comment_json(self._comment(number, comment)[1])

    def _change_comment(self, request: Request, number: str, comment: str) -> Any:
        pr, found = self._comment(number, comment)
        if request.user != found.author:
            raise ApiError(401, "You are not permitted to update this comment")
        if request.json().get("version") != found.version:
            raise ApiError(409, "The comment is out of date")
        found.text, found.version = _comment_text(request), found.version + 1
        for activity in pr.activities:
            if activity.get("comment", {}).get("id") == found.id:
                activity["comment"] = self._comment_json(found)
        return self._comment_json(found)

    def _delete_comment(self, _: Request, number: str, comment: str) -> Response:
        pr, found = self._comment(number, comment)
        del pr.comments[found.id]
        pr.activities = [a for a in pr.activities if a.get("comment", {}).get("id") != found.id]
        return Response(status=204)

    # --- builds and reports

    def _add_build(self, request: Request, commit: str) -> Response:
        build = request.json()
        if missing := {"key", "state", "url"} - {name for name, value in build.items() if value}:
            raise ApiError(400, f"{', '.join(sorted(missing))} is needed")
        self.builds.setdefault(self._resolve(commit), {})[build["key"]] = build
        return Response(status=204)

    def _get_build(self, request: Request, commit: str) -> Any:
        build = self.builds.get(commit, {}).get(request.query.get("key", ""))
        if build is None:
            raise ApiError(404, "No such build")
        return build

    def _put_report(self, request: Request, commit: str, key: str) -> Any:
        report = request.json()
        if not report.get("title") or len(report.get("data", ())) > 6:
            raise ApiError(400, "A report has a title and at most six facts")
        self.reports[self._resolve(commit), key] = report | {"key": key, "createdDate": now_ms()}
        return self.reports[commit, key]

    def _get_report(self, _: Request, commit: str, key: str) -> Any:
        if (commit, key) not in self.reports:
            raise ApiError(404, "No such report")
        return self.reports[commit, key]

    def _clear_annotations(self, _: Request, commit: str, key: str) -> Response:
        self.annotations.pop((commit, key), None)
        return Response(status=204)

    def _add_annotations(self, request: Request, commit: str, key: str) -> Response:
        self._get_report(request, commit, key)
        annotations = self.annotations.setdefault((commit, key), [])
        annotations += request.json()["annotations"]
        if len(annotations) > 1000:
            raise ApiError(400, "A report has at most a thousand annotations")
        return Response(status=204)

    def _get_annotations(self, _: Request, commit: str, key: str) -> Any:
        return {"annotations": self.annotations.get((commit, key), [])}

    # --- settings, for an administrator

    def _require_builds(self, request: Request) -> Any:
        self.required_builds.append(request.json() | {"id": len(self.required_builds) + 1})
        return self.required_builds[-1]

    def _list_webhooks(self, request: Request) -> Any:
        return _page(request, map(_webhook_json, self.webhooks.registered.values()))

    def _put_webhook(self, request: Request, number: str = "") -> Any:
        settings = request.json()
        secret = settings.get("configuration", {}).get("secret", "")
        return _webhook_json(self.webhooks.put(settings, number, secret=secret))

    def _verify_committers(self, _: Request) -> Any:
        self.verifies_committers = True
        return {"enabled": True}

    # --- shapes

    def _user_json(self, login: str) -> dict[str, Any]:
        return {
            "name": login, "slug": login.casefold(), "id": self.logins.index(login) + 1,
            "displayName": login, "emailAddress": f"{login}@bank.example",
            "active": True, "type": "NORMAL",
        }  # fmt: skip

    def _commit_json(self, commit: Commit) -> dict[str, Any]:
        author = commit.author
        # An address that belongs to nobody here is only a name.
        person = (
            self._user_json(author)
            if author in self.logins
            else {"name": author, "emailAddress": f"{author}@elsewhere.example"}
        )
        return {
            "id": commit.id, "displayId": commit.id[:11], "message": commit.message,
            "author": person, "authorTimestamp": commit.at,
            "committer": person, "committerTimestamp": commit.at,
            "parents": [{"id": parent, "displayId": parent[:11]} for parent in commit.parents],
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
            "fromRef": ref_json(pr.branch, pr.head), "toRef": ref_json(pr.target, pr.base),
            "author": self._participant_json(pr, pr.author, "AUTHOR"),
            "reviewers": [self._participant_json(pr, login, "REVIEWER") for login in pr.reviews],
            "participants": [],
        }  # fmt: skip

    def _comment_json(self, comment: Comment) -> dict[str, Any]:
        return {
            "id": comment.id, "version": comment.version, "text": comment.text,
            "author": self._user_json(comment.author), "severity": "NORMAL", "state": "OPEN",
        }  # fmt: skip


def _require_version(pr: PullRequest, version: object, state: str = "OPEN") -> None:
    if pr.state != state:
        raise ApiError(409, f"The pull request is {pr.state} already")
    if str(version) != str(pr.version):
        raise ApiError(409, "The pull request is out of date", exceptionName=_OUT_OF_DATE)


def _comment_text(request: Request) -> str:
    text = str(request.json()["text"])
    if not 0 < len(text) <= 32_768:
        raise ApiError(400, "A comment has from 1 to 32768 characters")
    return text


def _webhook_json(webhook: Webhook) -> Mapping[str, Any]:
    return {
        "id": webhook.id, "name": webhook.name, "url": webhook.url, "events": list(webhook.events),
        "active": True, "configuration": {"secret": "*****"} if webhook.secret else {},
    }  # fmt: skip


def _page(request: Request, values: Iterable[Any]) -> dict[str, Any]:
    found = list(values)
    start = int(request.query.get("start", 0))
    limit = min(int(request.query.get("limit", 25)), 1000)
    shown, is_last = found[start : start + limit], start + limit >= len(found)
    page = {"values": shown, "size": len(shown), "start": start, "limit": limit}
    return page | {"isLastPage": is_last, "nextPageStart": None if is_last else start + limit}
