"""Jira, Bitbucket and Confluence for tests: the fakes, or real ones when they are configured."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from uuid import uuid4

from lab.fakes.bitbucket import Bitbucket as FakeBitbucket
from lab.fakes.confluence import HOME
from lab.fakes.confluence import Confluence as FakeConfluence
from lab.fakes.jira import Jira as FakeJira
from lab.fakes.repository import MAIN
from lab.fakes.web import InProcessTransport
from lab.people import Person, Site, Workspace
from ruledesk.adapters.rest import Rest

DESK, AUTHOR, REVIEWER, OFFICER = "rule-desk", "i.bondar", "O.Koval", "n.shevchuk"
ADMIN = "admin"
FIRST_FILES = {"rules.yaml": "rules: []\n", "policy.yaml": "a: 1\n", "lists/staff.yaml": "b: 2\n"}


@dataclass(slots=True)
class World:
    """The products with their people, and the adapters of the desk."""

    workspace: Workspace
    tokens: dict[str, str]
    fakes: tuple[FakeJira, FakeBitbucket, FakeConfluence] | None = None
    """None: these are the real ones."""
    _closers: list[Callable[[], None]] = field(default_factory=list)

    def person(self, login: str) -> Person:
        person = Person(login, self.tokens[login], self.workspace)
        self._closers.append(person.close)
        return person

    def rest(self, name: str, login: str = DESK) -> Rest:
        """A product without an adapter, for what only a test wants to know."""
        site: Site = getattr(self.workspace, name.casefold())
        rest = Rest(name, site.url, self.tokens[login], site.transport)
        self._closers.append(rest.close)
        return rest

    def close(self) -> None:
        for close in self._closers:
            close()


def fake_world(files: Mapping[str, str] = FIRST_FILES) -> World:
    tokens = {login: uuid4().hex for login in (DESK, AUTHOR, REVIEWER, OFFICER, ADMIN)}
    jira, bitbucket, confluence = FakeJira(tokens), FakeBitbucket(tokens), FakeConfluence(tokens)
    bitbucket.commit(MAIN, files, "Перші правила", AUTHOR)
    confluence.add(HOME, "<p>Що тут є</p>", AUTHOR)
    workspace = Workspace(
        jira=Site("http://jira.example", InProcessTransport(jira)),
        bitbucket=Site("http://bitbucket.example", InProcessTransport(bitbucket)),
        confluence=Site("http://confluence.example", InProcessTransport(confluence)),
    )
    return World(workspace, tokens, (jira, bitbucket, confluence))
