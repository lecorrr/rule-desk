"""What people do in the three products, over the REST API that their browsers use as well.

The demo and the tests go through this, against the fakes or the real products.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import httpx

from ruledesk.adapters.rest import Rest


@dataclass(frozen=True, slots=True)
class Site:
    """One product as a client sees it. A test gives a transport and needs no network."""

    url: str
    transport: httpx.BaseTransport | None = None


@dataclass(frozen=True, slots=True)
class Workspace:
    """The three products, and where the rules live in them."""

    jira: Site
    bitbucket: Site
    confluence: Site
    project: str = "RULE"
    issue_type: str = "Зміна"
    incident_type: str = "Інцидент"
    waiting_status: str = "Чекає погодження"
    approved_status: str = "Погоджено"
    repository: tuple[str, str] = ("RULES", "posting")
    space: str = "RULES"


class Person:
    def __init__(self, login: str, token: str, workspace: Workspace) -> None:
        self.login = login
        self._workspace = workspace
        self._jira = Rest("Jira", workspace.jira.url, token, workspace.jira.transport)
        wiki, site = workspace.confluence, workspace.bitbucket
        self._confluence = Rest("Confluence", wiki.url, token, wiki.transport)
        self._bitbucket = Rest("Bitbucket", site.url, token, site.transport)
        self._uploads = httpx.Client(
            base_url=site.url,
            transport=site.transport,
            headers={"Authorization": f"Bearer {token}", "X-Atlassian-Token": "no-check"},
        )
        project, slug = workspace.repository
        self._repository = f"/rest/api/latest/projects/{project}/repos/{slug}"

    def close(self) -> None:
        for client in (self._jira, self._confluence, self._bitbucket, self._uploads):
            client.close()

    # --- Jira

    def open_issue(self, title: str, text: str = "", labels: tuple[str, ...] = ()) -> str:
        fields = {
            "project": {"key": self._workspace.project},
            "issuetype": {"name": self._workspace.issue_type},
            "summary": title,
            "description": text,
            "labels": list(labels),
        }
        return str(self._jira.call("POST", "/rest/api/2/issue", {"fields": fields})["key"])

    def label(self, issue: str, *labels: str) -> None:
        self._jira.call("PUT", f"/rest/api/2/issue/{issue}", {"fields": {"labels": list(labels)}})

    def approve_issue(self, issue: str) -> None:
        self.move_issue(issue, self._workspace.approved_status)

    def move_issue(self, issue: str, status: str) -> None:
        where = f"/rest/api/2/issue/{issue}/transitions"
        ways = {way["to"]["name"]: way["id"] for way in self._jira.get(where)["transitions"]}
        if status not in ways:
            raise LookupError(f"{issue} cannot move to «{status}», only to {sorted(ways)}")
        self._jira.call("POST", where, {"transition": {"id": ways[status]}})

    def status_of(self, issue: str) -> str:
        found = self._jira.get(f"/rest/api/2/issue/{issue}", fields="status")
        return str(found["fields"]["status"]["name"])

    def comments_on(self, issue: str) -> list[str]:
        found = self._jira.get(f"/rest/api/2/issue/{issue}/comment")
        return [comment["body"] for comment in found["comments"]]

    def labelled(self, label: str) -> list[str]:
        """The issues with a label, the latest first."""
        jql = f'project = "{self._workspace.project}" AND labels = "{label}"'
        return [one["key"] for one in self._jira.get("/rest/api/2/search", jql=jql)["issues"]]

    # --- Confluence

    def page(self, title: str) -> str:
        """Its text with the markup."""
        space = self._workspace.space
        found = self._confluence.get(
            "/rest/api/content", spaceKey=space, title=title, expand="body.storage"
        )
        if not found["results"]:
            raise LookupError(f"{space} has no page «{title}»")
        return str(found["results"][0]["body"]["storage"]["value"])

    # --- Bitbucket

    def propose(self, title: str, branch: str, files: Mapping[str, str]) -> int:
        """A branch off main with these files changed, and a pull request for it."""
        self.commit(branch, files, title, start="main")
        body = {
            "title": title,
            "fromRef": {"id": f"refs/heads/{branch}"},
            "toRef": {"id": "refs/heads/main"},
        }
        return int(self._bitbucket.call("POST", f"{self._repository}/pull-requests", body)["id"])

    def commit(
        self, branch: str, files: Mapping[str, str], message: str, start: str | None = None
    ) -> str:
        """One commit for each file that differs, as the editor of Bitbucket does it. Returns the
        last one."""
        made = ""
        for path, content in files.items():
            source = made or self.head(start or branch)
            now = self._content(path, source)
            if now == content:
                continue
            form = {"branch": branch, "content": content, "message": message}
            if now is not None:
                form["sourceCommitId"] = source
            if start is not None and not made:
                form["sourceBranch"] = start
            made = self._put_file(path, form)
        if not made:
            raise ValueError(f"there is nothing to commit to {branch}")
        return made

    def file(self, path: str, branch: str = "main") -> str:
        found = self._content(path, self.head(branch))
        if found is None:
            raise LookupError(f"{branch} has no {path}")
        return found

    def _put_file(self, path: str, form: Mapping[str, str]) -> str:
        parts = {name: (None, value.encode()) for name, value in form.items()}
        answer = self._uploads.put(f"{self._repository}/browse/{quote(path)}", files=parts)
        if not answer.is_success:
            raise RuntimeError(f"Bitbucket did not commit {path}: {answer.status_code}")
        return str(answer.json()["id"])

    def head(self, branch: str) -> str:
        until = f"refs/heads/{branch}"
        found = self._bitbucket.get(f"{self._repository}/commits", until=until, limit=1)
        return str(found["values"][0]["id"])

    def _content(self, path: str, commit: str) -> str | None:
        files = self._bitbucket.get(f"{self._repository}/files", at=commit, limit=1000)
        if path not in files["values"]:
            return None
        return self._bitbucket.text("GET", f"{self._repository}/raw/{quote(path)}", at=commit)

    def approve(self, number: int, status: str = "APPROVED") -> None:
        where = f"{self._repository}/pull-requests/{number}/participants/{self.login.casefold()}"
        self._bitbucket.call("PUT", where, {"status": status})

    def rename(self, number: int, title: str) -> None:
        found = self._pull_request(number)
        body = {"title": title, "version": found["version"], "reviewers": found["reviewers"]}
        self._bitbucket.call("PUT", f"{self._repository}/pull-requests/{number}", body)

    def redirect(self, number: int, branch: str) -> None:
        """The pull request goes to another branch from now on."""
        found = self._pull_request(number)
        body = {key: found[key] for key in ("title", "version", "reviewers")}
        body["toRef"] = {"id": f"refs/heads/{branch}"}
        self._bitbucket.call("PUT", f"{self._repository}/pull-requests/{number}", body)

    def merge(self, number: int) -> str:
        """Returns the merge commit."""
        self._finish(number, "merge")
        where = f"{self._repository}/pull-requests/{number}/activities"
        activities = self._bitbucket.get(where, limit=1000)["values"]
        return str(next(a["commit"]["id"] for a in activities if a["action"] == "MERGED"))

    def decline(self, number: int) -> None:
        self._finish(number, "decline")

    def reopen(self, number: int) -> None:
        self._finish(number, "reopen")

    def delete(self, number: int) -> None:
        body = {"version": self._pull_request(number)["version"]}
        self._bitbucket.call("DELETE", f"{self._repository}/pull-requests/{number}", body)

    def _finish(self, number: int, how: str) -> None:
        where = f"{self._repository}/pull-requests/{number}/{how}"
        self._bitbucket.call("POST", where, {}, version=self._pull_request(number)["version"])

    def comments_in(self, number: int) -> list[str]:
        where = f"{self._repository}/pull-requests/{number}/activities"
        activities = self._bitbucket.get(where, limit=1000)["values"]
        return [a["comment"]["text"] for a in activities if a["action"] == "COMMENTED"]

    def _pull_request(self, number: int) -> Any:
        return self._bitbucket.get(f"{self._repository}/pull-requests/{number}")
