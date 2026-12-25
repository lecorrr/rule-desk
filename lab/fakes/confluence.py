"""One space of Confluence Data Center 10.2: a tree of pages with versions."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from lab.fakes.web import ApiError, Product, Request, Values

HOME = "Правила автопроведення"
"""The page under which the desk keeps its own."""
_LONGEST_TITLE = 255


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
        self.route("GET", "/rest/api/content", self._search)
        self.route("POST", "/rest/api/content", self._create)
        self.route("GET", r"/rest/api/content/(?P<number>\d+)", self._get)
        self.route("PUT", r"/rest/api/content/(?P<number>\d+)", self._update)

    def error_body(self, error: ApiError) -> Any:
        return {"statusCode": error.status, "message": str(error), "reason": "Refused"}

    def page(self, number: str) -> Page:
        if int(number) not in self.pages:
            raise ApiError(404, f"No content found with id: {number}")
        return self.pages[int(number)]

    def find(self, title: str) -> Page | None:
        # Confluence tells titles apart by their letters and not by their case.
        wanted = title.casefold()
        return next((page for page in self.pages.values() if page.title.casefold() == wanted), None)

    def add(self, title: str, body: str, user: str, parent: int | None = None) -> Page:
        page = Page(self.new_id(), title, body, parent, user, _now())
        self.pages[page.id] = page
        return page

    def _search(self, request: Request) -> Any:
        if request.query.get("spaceKey") != self.space:
            raise ApiError(404, "No space with this key")
        page = self.find(request.query["title"])
        found = [] if page is None else [_page_json(page, request)]
        return {"results": found, "start": 0, "limit": 25, "size": len(found)}

    def _get(self, request: Request, number: str) -> Any:
        return _page_json(self.page(number), request)

    def _create(self, request: Request) -> Any:
        content = request.json()
        if content["space"]["key"] != self.space:
            raise ApiError(404, "No space with this key")
        title, body, parent = self._checked(content)
        if self.find(title) is not None:
            raise ApiError(
                400, f"A page with this title already exists: A page already exists with the title "
                f"{title} in the space with key {self.space}"
            )  # fmt: skip
        page = self.add(title, body, request.user, parent)
        page.message = content.get("version", {}).get("message", "")
        return _page_json(page, request)

    def _update(self, request: Request, number: str) -> Any:
        page, content = self.page(number), request.json()
        title, body, parent = self._checked(content)
        if content["version"]["number"] != page.version + 1:
            raise ApiError(409, "Version must be incremented on update. "
                                f"Current version is: {page.version}")  # fmt: skip
        same_title = self.find(title)
        if same_title is not None and same_title.id != page.id:
            raise ApiError(400, "A page with this title already exists")
        page.title, page.body, page.parent = title, body, parent or page.parent
        page.version += 1
        page.message = content["version"].get("message", "")
        page.author, page.at = request.user, _now()
        return _page_json(page, request)

    def _checked(self, content: Any) -> tuple[str, str, int | None]:
        """The title, the text and the parent, if Confluence would take them."""
        title, storage = content["title"], content["body"]["storage"]
        if content["type"] != "page" or not 0 < len(title) <= _LONGEST_TITLE:
            raise ApiError(400, f"A page has a title of 1 to {_LONGEST_TITLE} characters")
        if storage["representation"] != "storage":
            raise ApiError(400, "The fake knows only the storage format")
        try:
            ET.fromstring(f"<body>{storage['value']}</body>")  # noqa: S314 - sent by the desk
        except ET.ParseError as error:
            raise ApiError(400, f"Error parsing xhtml: {error}") from error
        ancestors = content.get("ancestors")
        parent = self.page(ancestors[-1]["id"]).id if ancestors else None
        return title, storage["value"], parent


def _page_json(page: Page, request: Request) -> dict[str, Any]:
    found: dict[str, Any] = {
        "id": str(page.id), "type": "page", "status": "current", "title": page.title,
        "_links": {"webui": f"/pages/viewpage.action?pageId={page.id}"},
    }  # fmt: skip
    expanded = request.query.get("expand", "").split(",")
    if request.method != "GET" or "version" in expanded:
        found["version"] = {
            "number": page.version, "message": page.message, "when": page.at,
            "by": {"type": "known", "username": page.author}, "minorEdit": False,
        }  # fmt: skip
    if request.method != "GET" or "body.storage" in expanded:
        found["body"] = {"storage": {"value": page.body, "representation": "storage"}}
    return found


def _now() -> str:
    return f"{datetime.now(UTC):%Y-%m-%dT%H:%M:%S}.000Z"
