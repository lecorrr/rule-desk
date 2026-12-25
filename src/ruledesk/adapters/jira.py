"""One project in Jira Data Center.

Who approved a change is read from the history of the issue, never from its present status alone:
the history says who moved it, and its entries are numbered in order.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from ruledesk.adapters.rest import Rest
from ruledesk.core.change import Stage
from ruledesk.core.flow import Issue, IssueApproval
from ruledesk.ports import RejectedError

_API = "/rest/api/2"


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
