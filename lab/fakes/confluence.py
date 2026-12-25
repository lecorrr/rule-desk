"""One space of Confluence Data Center 10.2: a tree of pages with versions."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from lab.fakes.web import ApiError, Product, Values

HOME = "Правила автопроведення"
"""The page under which the desk keeps its own."""


@dataclass(slots=True)
class Page:
    id: int
    title: str
    body: str
    parent: int | None
    author: str
    at: str
    message: str = ""
    """About the version, as its author wrote it."""
    version: int = 1


class Confluence(Product):
    name = "Confluence"
    port = 8090
    stored = ("pages",)
    last_id = 65_536

    def __init__(self, tokens: Values, space: str = "RULES") -> None:
        super().__init__(tokens)
        self.space = space
        self.pages: dict[int, Page] = {}

    def error_body(self, error: ApiError) -> Any:
        return {"statusCode": error.status, "message": str(error), "reason": "Refused"}

    def add(self, title: str, body: str, user: str, parent: int | None = None) -> Page:
        page = Page(self.new_id(), title, body, parent, user, _now())
        self.pages[page.id] = page
        return page


def _now() -> str:
    return f"{datetime.now(UTC):%Y-%m-%dT%H:%M:%S}.000Z"
