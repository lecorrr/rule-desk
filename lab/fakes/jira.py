"""One project of Jira Data Center 11.3: issues, a workflow, comments and the history of it all."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from lab.fakes.web import ApiError, Product, Values
from lab.fakes.webhooks import Sender, discard

NEW, WAITING, APPROVED = "Новий", "Чекає погодження", "Погоджено"
STATUSES = (
    *(NEW, WAITING, APPROVED, "На тесті", "Чекає вікна", "Під наглядом"),
    *("Завершено", "Повернуто назад", "Зупинено"),
)
ISSUE_TYPES = ("Зміна", "Інцидент")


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
        self.route("GET", f"/rest/api/2/project/{project}/statuses", lambda _: _WORKFLOWS)

    def error_body(self, error: ApiError) -> Any:
        return {"errorMessages": [str(error)], "errors": {}}


def _status(name: str) -> dict[str, str]:
    return {"id": str(10_000 + STATUSES.index(name)), "name": name}


_WORKFLOWS = [
    {"id": str(place), "name": name, "subtask": False, "statuses": list(map(_status, STATUSES))}
    for place, name in enumerate(ISSUE_TYPES, start=1)
]
"""Both types have the same workflow here."""
