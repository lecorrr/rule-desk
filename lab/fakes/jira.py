"""One project of Jira Data Center 11.3: issues, a workflow, comments and the history of it all."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from lab.fakes.web import ApiError, Product, Request, Response, Values
from lab.fakes.webhooks import Sender, Webhook, discard

NEW, WAITING, APPROVED = "Новий", "Чекає погодження", "Погоджено"
STATUSES = (
    *(NEW, WAITING, APPROVED, "На тесті", "Чекає вікна", "Під наглядом"),
    *("Завершено", "Повернуто назад", "Зупинено"),
)
ISSUE_TYPES = ("Зміна", "Інцидент")

_SEARCH = re.compile(
    r'project = "(?P<project>[^"]+)" AND labels = "(?P<label>[^"]+)"'
    r"(?P<own> AND creator = currentUser\(\))?"
)
_LONGEST_TEXT = 32_767


def _now() -> str:
    return f"{datetime.now(UTC):%Y-%m-%dT%H:%M:%S}.000+0000"


@dataclass(slots=True)
class Issue:
    id: int
    key: str
    type: str
    summary: str
    description: str
    author: str
    labels: list[str]
    status: str = NEW
    created: str = field(default_factory=_now)
    comments: list[dict[str, Any]] = field(default_factory=list)
    histories: list[dict[str, Any]] = field(default_factory=list)
    """Who changed what, the latest last."""


class Jira(Product):
    name = "Jira"
    port = 8080
    stored = ("issues",)
    last_id = 10_000

    def __init__(self, tokens: Values, project: str = "RULE", sender: Sender = discard) -> None:
        super().__init__(tokens, sender)
        self.project = project
        self.issues: dict[str, Issue] = {}
        issue = r"/rest/api/2/issue/(?P<key>[^/]+)"
        self.route("POST", "/rest/api/2/issue", self._create)
        self.route("GET", issue, self._get)
        self.route("PUT", issue, self._edit)
        self.route("GET", f"{issue}/transitions", self._list_transitions)
        self.route("POST", f"{issue}/transitions", self._make_transition)
        self.route("GET", f"{issue}/comment", self._list_comments)
        self.route("POST", f"{issue}/comment", self._add_comment)
        self.route("GET", "/rest/api/2/search", self._search)
        self.route("GET", "/rest/api/2/myself", lambda request: self._user_json(request.user))
        self.route("GET", f"/rest/api/2/project/{project}/statuses", lambda _: _WORKFLOWS)
        webhooks = "/rest/jira-webhook/1.0/webhooks"
        self.route_for_admin("GET", webhooks, self._list_webhooks)
        self.route_for_admin("POST", webhooks, self._put_webhook)
        self.route_for_admin("PUT", rf"{webhooks}/(?P<number>\d+)", self._put_webhook)

    def error_body(self, error: ApiError) -> Any:
        return {"errorMessages": [str(error)], "errors": {}}

    # --- issues

    def issue(self, key: str) -> Issue:
        if key not in self.issues:
            raise ApiError(404, "Issue Does Not Exist")
        return self.issues[key]

    def _create(self, request: Request) -> Response:
        fields = request.json()["fields"]
        type_ = fields["issuetype"]["name"]
        if fields["project"]["key"] != self.project or type_ not in ISSUE_TYPES:
            raise ApiError(400, "valid project and issue type are required")
        if not 0 < len(fields["summary"]) <= 255 or "\n" in fields["summary"]:
            raise ApiError(400, "The summary has from 1 to 255 characters, in one line")
        issue = Issue(
            id=self.new_id(),
            key=f"{self.project}-{len(self.issues) + 1}",
            type=type_,
            summary=fields["summary"],
            description=_text(fields.get("description", "")),
            author=request.user,
            labels=_labels(fields.get("labels", [])),
        )
        self.issues[issue.key] = issue
        self._send_webhook("jira:issue_created", issue, request.user)
        return Response({"id": str(issue.id), "key": issue.key, "self": f"/issue/{issue.id}"}, 201)

    def _get(self, request: Request, key: str) -> Any:
        issue = self.issue(key)
        wanted = request.query.get("fields", "").split(",")
        fields = self._fields_json(issue)
        if any(wanted):
            fields = {name: fields[name] for name in wanted if name in fields}
        found: dict[str, Any] = {"id": str(issue.id), "key": issue.key, "fields": fields}
        if "changelog" in request.query.get("expand", "").split(","):
            size = len(issue.histories)
            page = {"startAt": 0, "maxResults": size, "total": size}
            found["changelog"] = page | {"histories": issue.histories}
        return found

    def _edit(self, request: Request, key: str) -> Response:
        issue, fields = self.issue(key), request.json()["fields"]
        if unknown := fields.keys() - {"summary", "description", "labels"}:
            raise ApiError(400, f"Field '{min(unknown)}' cannot be set")
        items = []
        for name, value in fields.items():
            before = getattr(issue, name)
            after = _labels(value) if name == "labels" else _text(value)
            if after != before:
                items.append(_history_item(name, ("", _joined(before)), ("", _joined(after))))
                setattr(issue, name, after)
        if items:
            self._add_history(issue, request.user, items)
        return Response(status=204)

    def _add_history(self, issue: Issue, user: str, items: Iterable[dict[str, Any]]) -> None:
        entry = {"id": str(self.new_id()), "author": self._user_json(user), "created": _now()}
        issue.histories.append(entry | {"items": list(items)})
        self._send_webhook("jira:issue_updated", issue, user)

    def _send_webhook(self, event: str, issue: Issue, user: str) -> None:
        about = {"id": str(issue.id), "key": issue.key, "fields": self._fields_json(issue)}
        payload = {"webhookEvent": event, "user": self._user_json(user), "issue": about}
        self.webhooks.send(event, payload)

    # --- the workflow

    def transitions(self, issue: Issue) -> dict[str, str]:
        """The statuses that can come next, by the id of the transition. Approving is only for what
        waits for approval."""
        return {
            str(number): status
            for number, status in enumerate(STATUSES, start=11)
            if status != issue.status and (status != APPROVED or issue.status == WAITING)
        }

    def _list_transitions(self, _: Request, key: str) -> Any:
        found = self.transitions(self.issue(key))
        shown = [{"id": id_, "name": name, "to": _status(name)} for id_, name in found.items()]
        return {"expand": "transitions", "transitions": shown}

    def _make_transition(self, request: Request, key: str) -> Response:
        issue, id_ = self.issue(key), str(request.json()["transition"]["id"])
        transitions = self.transitions(issue)
        if id_ not in transitions:
            raise ApiError(400, "It seems that you have tried to perform a workflow operation "
                                f"({id_}) that is not valid for the current state")  # fmt: skip
        self.move(issue, transitions[id_], request.user)
        return Response(status=204)

    def move(self, issue: Issue, status: str, user: str) -> None:
        before, after = _status(issue.status), _status(status)
        issue.status = status
        item = _history_item("status", (before["id"], before["name"]), (after["id"], after["name"]))
        self._add_history(issue, user, [item])

    # --- comments

    def _list_comments(self, request: Request, key: str) -> Any:
        comments = self.issue(key).comments
        newest_first = request.query.get("orderBy") == "-created"
        start = int(request.query.get("startAt", 0))
        limit = int(request.query.get("maxResults", 1_048_576))
        found = comments[::-1] if newest_first else comments
        page = {"startAt": start, "maxResults": limit, "total": len(comments)}
        return page | {"comments": found[start : start + limit]}

    def _add_comment(self, request: Request, key: str) -> Response:
        issue, body = self.issue(key), _text(request.json()["body"])
        if not body.strip():
            raise ApiError(400, "Comment body can not be empty!")
        author = self._user_json(request.user)
        comment = {"id": str(self.new_id()), "author": author, "body": body, "created": _now()}
        issue.comments.append(comment)
        self._send_webhook("jira:issue_updated", issue, request.user)
        return Response(comment, 201)

    # --- everything else

    def _search(self, request: Request) -> Any:
        """The searches that the desk and the people of the lab make."""
        wanted = _SEARCH.fullmatch(request.query["jql"])
        if wanted is None:
            raise ApiError(400, "Error in the JQL Query: the fake knows only one shape")
        if wanted["project"] != self.project:
            raise ApiError(400, "The value does not exist for the field 'project'.")
        found = [
            issue
            for issue in self.issues.values()
            if wanted["label"] in issue.labels
            and (not wanted["own"] or issue.author == request.user)
        ]
        found.reverse()
        limit = int(request.query.get("maxResults", 50))
        shown = [{"id": str(issue.id), "key": issue.key} for issue in found[:limit]]
        return {"startAt": 0, "maxResults": limit, "total": len(found), "issues": shown}

    def _list_webhooks(self, _: Request) -> Any:
        return [_webhook_json(webhook) for webhook in self.webhooks.registered.values()]

    def _put_webhook(self, request: Request, number: str = "") -> Response:
        settings = request.json()
        configuration = settings.get("configuration", {})
        webhook = self.webhooks.put(
            settings,
            number,
            secret=configuration.get("SECRET", ""),
            has_body=configuration.get("EXCLUDE_BODY") != "true",
        )
        return Response(_webhook_json(webhook), 200 if number else 201)

    def _fields_json(self, issue: Issue) -> dict[str, Any]:
        return {
            "summary": issue.summary, "description": issue.description, "labels": issue.labels,
            "status": _status(issue.status), "issuetype": {"name": issue.type},
            "creator": self._user_json(issue.author), "reporter": self._user_json(issue.author),
            "created": issue.created, "project": {"key": self.project},
        }  # fmt: skip

    def _user_json(self, login: str) -> dict[str, Any]:
        return {
            "name": login, "key": f"JIRAUSER{10_000 + self.logins.index(login)}",
            "displayName": login, "emailAddress": f"{login}@bank.example", "active": True,
        }  # fmt: skip


def _status(name: str) -> dict[str, str]:
    return {"id": str(10_000 + STATUSES.index(name)), "name": name}


_WORKFLOWS = [
    {"id": str(place), "name": name, "subtask": False, "statuses": list(map(_status, STATUSES))}
    for place, name in enumerate(ISSUE_TYPES, start=1)
]
"""Both types have the same workflow here."""


def _history_item(name: str, before: tuple[str, str], after: tuple[str, str]) -> dict[str, Any]:
    """A field, with its id and its text before and after."""
    return {
        "field": name, "fieldtype": "jira",
        "from": before[0], "fromString": before[1], "to": after[0], "toString": after[1],
    }  # fmt: skip


def _joined(value: object) -> str:
    return " ".join(value) if isinstance(value, list) else str(value)


def _text(value: object) -> str:
    if not isinstance(value, str) or len(value) > _LONGEST_TEXT:
        raise ApiError(400, f"A text has at most {_LONGEST_TEXT} characters")
    return value


def _labels(labels: list[str]) -> list[str]:
    if spaced := [label for label in labels if " " in label]:
        raise ApiError(400, f"The label '{spaced[0]}' contains spaces which is invalid.")
    return sorted(set(labels))


def _webhook_json(webhook: Webhook) -> dict[str, Any]:
    return {
        "id": webhook.id, "name": webhook.name, "url": webhook.url, "events": list(webhook.events),
        "active": True, "configuration": {"SECRET": "*****"} if webhook.secret else {},
    }  # fmt: skip
