"""What an administrator sets up once in the products, so that nobody has to click it together.

Every step can be repeated. Without `apply` a step only looks.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any
from urllib.parse import quote

from ruledesk.adapters.jira import Project
from ruledesk.adapters.rest import Rest

WEBHOOK = "rule-desk"
_JIRA_EVENTS = ["jira:issue_created", "jira:issue_updated"]
_BITBUCKET_EVENTS = [
    "pr:opened",
    "pr:from_ref_updated",
    "pr:modified",
    "pr:reviewer:approved",
    "pr:reviewer:unapproved",
    "pr:reviewer:needs_work",
    "pr:merged",
    "pr:declined",
    "pr:deleted",
    "repo:refs_changed",
]
_OWN_COMMITS = "com.atlassian.bitbucket.server.bitbucket-bundled-hooks:verify-committer-hook"


class State(StrEnum):
    THERE = "є"
    DONE = "зроблено"
    MISSING = "бракує"


@dataclass(frozen=True, slots=True)
class Finding:
    what: str
    state: State


def _found(what: str, *, is_there: bool, apply: bool) -> Finding:
    if is_there:
        return Finding(what, State.THERE)
    return Finding(what, State.DONE if apply else State.MISSING)


class BitbucketAdministration:
    def __init__(self, rest: Rest, project: str, repository: str, main_branch: str) -> None:
        self._rest = rest
        self._where = f"projects/{quote(project, safe='')}/repos/{quote(repository, safe='')}"
        self._api = f"/rest/api/latest/{self._where}"
        self._main_branch = main_branch

    def webhook(self, url: str, secret: str, *, apply: bool) -> Finding:
        wanted = {"name": WEBHOOK, "url": url, "events": sorted(_BITBUCKET_EVENTS), "active": True}
        there = self._rest.get(f"{self._api}/webhooks", limit=1_000)["values"]
        body = wanted | {"configuration": {"secret": secret}}
        is_there = _put_webhook(self._rest, f"{self._api}/webhooks", there, body, apply=apply)
        return _found("Bitbucket: вебхук", is_there=is_there, apply=apply)

    def required_builds(self, keys: Sequence[str], *, apply: bool) -> Finding:
        """Nobody merges before the desk has said that the check and the approvals are there."""
        where = f"/rest/required-builds/latest/{self._where}/condition"
        branch = f"refs/heads/{self._main_branch}"
        there = self._rest.get(f"{where}s", limit=1_000)["values"]
        is_there = any(
            set(keys) <= set(one["buildParentKeys"]) and one["refMatcher"]["id"] == branch
            for one in there
        )
        if apply and not is_there:
            matcher = {"id": branch, "type": {"id": "BRANCH"}}
            self._rest.call("POST", where, {"buildParentKeys": list(keys), "refMatcher": matcher})
        return _found(
            f"Bitbucket: обов'язкові збірки {', '.join(keys)}", is_there=is_there, apply=apply
        )

    def own_commits_only(self, *, apply: bool) -> Finding:
        """Without this anybody could push a commit under the name of somebody else, and then
        approve what is their own."""
        where = f"{self._api}/settings/hooks/{_OWN_COMMITS}"
        is_there = bool(self._rest.get(where)["enabled"])
        if apply and not is_there:
            self._rest.call("PUT", f"{where}/enabled")
        return _found("Bitbucket: Verify Committer", is_there=is_there, apply=apply)


class JiraAdministration:
    def __init__(self, rest: Rest, project: Project) -> None:
        self._rest = rest
        self._project = project

    def webhook(self, url: str, secret: str, *, apply: bool) -> Finding:
        where = "/rest/jira-webhook/1.0/webhooks"
        wanted = {"name": WEBHOOK, "url": url, "events": sorted(_JIRA_EVENTS), "active": True}
        # A webhook of Jira is about all of its projects. Without a filter the whole bank would wake
        # the desk. And nobody reads the body, so it does not have to travel.
        configuration = {
            "SECRET": secret,
            "FILTERS": f"project = {self._project.key}",
            "EXCLUDE_BODY": "true",
        }
        body = wanted | {"configuration": configuration}
        is_there = _put_webhook(self._rest, where, self._rest.get(where), body, apply=apply)
        return _found("Jira: вебхук", is_there=is_there, apply=apply)

    def names(self) -> Iterator[Finding]:
        """Whether the workflow has every name in the settings. Only a person can add one."""
        key = quote(self._project.key, safe="")
        types = self._rest.get(f"/rest/api/2/project/{key}/statuses")
        statuses = {status["name"] for one in types for status in one["statuses"]}
        for name in dict.fromkeys(self._project.statuses.values()):
            yield _found(f"Jira: статус «{name}»", is_there=name in statuses, apply=False)
        incident = self._project.incident_type
        is_there = incident in {one["name"] for one in types}
        yield _found(f"Jira: тип задачі «{incident}»", is_there=is_there, apply=False)


def _put_webhook(rest: Rest, where: str, there: Any, body: dict[str, Any], *, apply: bool) -> bool:
    """Whether the webhook was as it has to be, as far as the product shows it. Its secret is not
    shown, so it is written each time."""
    found = next((one for one in there if one["name"] == body["name"]), None)
    if apply:
        if found is None:
            rest.call("POST", where, body)
        else:
            rest.call("PUT", f"{where}/{found['id']}", body)
    return found is not None and all(
        (sorted(found[name]) if name == "events" else found[name]) == body[name]
        for name in ("url", "events", "active")
    )
