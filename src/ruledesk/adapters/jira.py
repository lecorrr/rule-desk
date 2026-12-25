"""One project in Jira Data Center.

Who approved a change is read from the history of the issue, never from its present status alone:
the history says who moved it, and its entries are numbered in order.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from ruledesk.adapters.rest import Rest
from ruledesk.core.change import Stage
from ruledesk.core.flow import Issue, IssueApproval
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
from ruledesk.ports import RejectedError

_API = "/rest/api/2"
_LATEST_COMMENTS = 100


@dataclass(frozen=True, slots=True)
class Project:
    """What the project in Jira calls things."""

    key: str
    statuses: Mapping[Stage, str]
    """The status that goes with a stage. A stage without one leaves the issue where it is."""
    emergency_label: str
    incident_type: str


class Jira:
    def __init__(self, rest: Rest, project: Project) -> None:
        self._rest = rest
        self._project = project
        self._own_name = ""

    # --- reading

    def issue(self, key: str) -> Issue | None:
        if key.rpartition("-")[0] != self._project.key:
            return None
        found = self._history(key)
        if found is None:
            return None
        fields = found["fields"]
        return Issue(
            key=found["key"],
            is_emergency=self._project.emergency_label in fields["labels"],
            approval=self._approval(found),
        )

    def _history(self, key: str) -> Any | None:
        where = f"{_API}/issue/{quote(key, safe='')}"
        found = self._rest.find(where, fields="status,labels", expand="changelog")
        if found is None:
            return None
        log = found["changelog"]
        if log["total"] > len(log["histories"]):
            raise RejectedError(f"Jira: {key}: got only a part of its history", 413)
        return found

    def _approval(self, found: Any) -> IssueApproval | None:
        """The move that brought the issue to the approved status, if it is still there."""
        status = found["fields"]["status"]
        if status["name"] != self._project.statuses[Stage.APPROVED]:
            return None
        moves = [
            (int(entry["id"]), entry.get("author"), item["to"])
            for entry in found["changelog"]["histories"]
            for item in entry["items"]
            if item["field"] == "status"
        ]
        if not moves:
            return None
        number, author, to = max(moves, key=lambda move: move[0])
        if author is None or to != status["id"]:
            return None
        return IssueApproval(str(author["name"]).casefold(), number)

    def last_entry(self, key: str) -> int:
        found = self._history(key)
        if found is None:
            raise RejectedError(f"Jira: {key} is not there", 404)
        return max((int(entry["id"]) for entry in found["changelog"]["histories"]), default=0)

    # --- writing

    def comment(self, key: str, blocks: Blocks, mark: str) -> None:
        where = f"{_API}/issue/{quote(key, safe='')}/comment"
        anchor = f"{{anchor:{mark}}}"  # nobody sees it, and a comment has nothing else for this
        latest = self._rest.get(where, orderBy="-created", maxResults=_LATEST_COMMENTS)
        ours = (one["body"] for one in latest["comments"] if self._is_own(one.get("author")))
        if not any(anchor in body for body in ours):
            self._rest.call("POST", where, {"body": f"{anchor}{wiki_markup(blocks)}"})

    def _is_own(self, author: Any) -> bool:
        """Anybody who can comment can write a mark, and could keep the desk silent that way."""
        self._own_name = self._own_name or str(self._rest.get(f"{_API}/myself")["name"])
        return author is not None and author["name"] == self._own_name

    def move(self, key: str, stage: Stage) -> None:
        wanted = self._project.statuses.get(stage)
        if wanted is None:
            return
        where = f"{_API}/issue/{quote(key, safe='')}"
        now = self._rest.get(where, fields="status")["fields"]["status"]["name"]
        if now == wanted:
            return
        ways = self._rest.get(f"{where}/transitions")["transitions"]
        way = next((way["id"] for way in ways if way["to"]["name"] == wanted), None)
        if way is None:
            raise RejectedError(
                f"Jira: {key}: the workflow has no way from «{now}» to «{wanted}»", 409
            )
        self._rest.call("POST", f"{where}/transitions", {"transition": {"id": way}})

    def report_incident(self, about: str, title: str, blocks: Blocks, mark: str) -> str:
        """An issue with the mark that somebody else has made is not the incident."""
        jql = f'project = "{self._project.key}" AND labels = "{mark}" AND creator = currentUser()'
        found = self._rest.get(f"{_API}/search", jql=jql, fields="key", maxResults=1)["issues"]
        if found:
            return str(found[0]["key"])
        fields = {
            "project": {"key": self._project.key},
            "issuetype": {"name": self._project.incident_type},
            "summary": title[:255],
            "description": f"{about}\n\n{wiki_markup(blocks)}",
            "labels": [mark],
        }
        return str(self._rest.call("POST", f"{_API}/issue", {"fields": fields})["key"])


# --- wiki markup

_SPECIAL = re.compile(r"[\\*_+^~{}\[\]|!?#:;()&@-]")
_START = re.compile(r"^(h[1-6]|bq)\.")


def _escaped(text: str) -> str:
    """Special characters as entities. A backslash would not do: two of them are a line break."""
    marked = _SPECIAL.sub(lambda found: f"&#{ord(found.group())};", one_line(text))
    return _START.sub(r"\1&#46;", marked)


def _line(line: Line) -> str:
    if isinstance(line, Link):
        return f"[{_escaped(line.text)}|{quote(line.url, safe=':/?&=%#.-_~')}]"
    return _escaped(line)


def _row(cells: tuple[Line, ...], border: str) -> str:
    return border + border.join(_line(cell) or " " for cell in cells) + border


def _block(block: Block) -> str:
    match block:
        case Heading():
            return f"h3. {_escaped(block.text)}"
        case Paragraph():
            return "".join(map(_line, block.lines))
        case Bullets():
            return "\n".join(f"* {_line(item)}" for item in block.items)
        case Table():
            head = [_row(block.header, "||")] if any(block.header) else []
            return "\n".join([*head, *(_row(row, "|") for row in block.rows)])


def wiki_markup(blocks: Blocks) -> str:
    return "\n\n".join(map(_block, blocks))
