"""What the desk relies on in Confluence."""

from __future__ import annotations

import pytest
from world import World

from ruledesk.adapters.confluence import Confluence
from ruledesk.core.text import Heading, Link, Table, paragraph
from ruledesk.ports import RejectedError

BLOCKS = (
    Heading(text="Правила <b>&amp;</b> «лапки»"),
    paragraph("Тут: ", Link(text="посилання", url="https://bank.example/?a=1&b=2")),
    Table(header=("Було", "Стане"), rows=(("1", "2"), ("", "3"))),
)


def _version_of(world: World, page: str) -> int:
    found = world.rest("Confluence").get(f"/rest/api/content/{page}", expand="version")
    return int(found["version"]["number"])


def test_a_page_is_created_and_then_kept_up_to_date(world: World, name: str) -> None:
    confluence, title = world.confluence, f"Правила {name}"
    page = confluence.put_page(title, BLOCKS)
    assert _version_of(world, page) == 1
    assert confluence.put_page(title, BLOCKS) == page
    assert _version_of(world, page) == 1, "nothing changed, so there is no new version"
    assert confluence.put_page(title, (paragraph("Інше"),)) == page
    assert _version_of(world, page) == 2
    assert confluence.put_page(title, BLOCKS) == page
    assert _version_of(world, page) == 3


def test_a_parent_that_is_not_there(world: World, name: str) -> None:
    with pytest.raises(RejectedError, match="has no page"):
        Confluence(world.rest("Confluence"), world.workspace.space, name).put_page("a", BLOCKS)
