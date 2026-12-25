"""One space in Confluence Data Center. The desk keeps its pages under one that the bank has."""

from __future__ import annotations

import re
from html import escape
from typing import Any

from ruledesk.adapters.rest import Rest
from ruledesk.core.model import digest_of
from ruledesk.core.text import Block, Blocks, Bullets, Heading, Line, Link, Paragraph, Table
from ruledesk.ports import RejectedError

_CONTENT = "/rest/api/content"


class Confluence:
    def __init__(self, rest: Rest, space: str, home_page: str) -> None:
        self._rest = rest
        self._space = space
        self._home_page = home_page

    def put_page(self, title: str, blocks: Blocks) -> str:
        """The digest of what the desk wrote stands in the message of the version. When it is still
        the latest one, there is nothing to do. When a person edited the page, it is written anew.
        """
        body = storage_format(blocks)
        version = {"message": f"rule-desk {digest_of(body)[:16]}", "minorEdit": True}
        found = self._find(title)
        if found is not None and found["version"].get("message") == version["message"]:
            return str(found["id"])
        page: dict[str, Any] = {
            "type": "page",
            "title": title,
            "space": {"key": self._space},
            "body": {"storage": {"value": body, "representation": "storage"}},
            "ancestors": [{"id": self._home()}],
        }
        if found is None:
            created = self._rest.call("POST", _CONTENT, page | {"version": version | {"number": 1}})
            return str(created["id"])
        version["number"] = found["version"]["number"] + 1
        changed = page | {"id": found["id"], "version": version}
        self._rest.call("PUT", f"{_CONTENT}/{found['id']}", changed)
        return str(found["id"])

    def has_home(self) -> bool:
        return self._find(self._home_page) is not None

    def _find(self, title: str) -> Any | None:
        found = self._rest.get(
            _CONTENT, spaceKey=self._space, title=title, type="page", expand="version"
        )
        return found["results"][0] if found["results"] else None

    def _home(self) -> str:
        found = self._find(self._home_page)
        if found is None:
            where = f"the space {self._space} has no page «{self._home_page}»"
            raise RejectedError(f"Confluence: {where}", 404)
        return str(found["id"])


# --- storage format

_NOT_IN_XML = re.compile("[^\t\n\r\u0020-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")


def _escaped(text: str) -> str:
    return escape(_NOT_IN_XML.sub("\ufffd", text))


def _line(line: Line) -> str:
    if isinstance(line, Link):
        return f'<a href="{_escaped(line.url)}">{_escaped(line.text)}</a>'
    return _escaped(line)


def _cells(cells: tuple[Line, ...], tag: str) -> str:
    return "".join(f"<{tag}>{_line(cell)}</{tag}>" for cell in cells)


def _block(block: Block) -> str:
    match block:
        case Heading():
            return f"<h2>{_escaped(block.text)}</h2>"
        case Paragraph():
            return f"<p>{''.join(map(_line, block.lines))}</p>"
        case Bullets():
            return f"<ul>{''.join(f'<li>{_line(item)}</li>' for item in block.items)}</ul>"
        case Table():
            head = f"<tr>{_cells(block.header, 'th')}</tr>" if any(block.header) else ""
            rows = "".join(f"<tr>{_cells(row, 'td')}</tr>" for row in block.rows)
            return f"<table><tbody>{head}{rows}</tbody></table>"


def storage_format(blocks: Blocks) -> str:
    return "".join(map(_block, blocks))
