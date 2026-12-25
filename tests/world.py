"""Jira, Bitbucket and Confluence for tests: the fakes, or real ones when they are configured."""

from __future__ import annotations

import os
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
from ruledesk.adapters.bitbucket import Bitbucket
from ruledesk.adapters.confluence import Confluence
from ruledesk.adapters.jira import Jira, Project
from ruledesk.adapters.rest import Rest
from ruledesk.core.change import Stage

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

    @property
    def bitbucket(self) -> Bitbucket:
        return Bitbucket(self.rest("Bitbucket"), *self.workspace.repository, main_branch="main")

    @property
    def jira(self) -> Jira:
        statuses = {
            Stage.APPROVAL: self.workspace.waiting_status,
            Stage.APPROVED: self.workspace.approved_status,
        }
        incident = self.workspace.incident_type
        project = Project(self.workspace.project, statuses, "emergency", incident)
        return Jira(self.rest("Jira"), project)

    @property
    def confluence(self) -> Confluence:
        return Confluence(self.rest("Confluence"), self.workspace.space, HOME)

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


_REAL = {
    name: os.environ.get(f"RULE_DESK_CONTRACT_{name}", "")
    for name in ("JIRA", "BITBUCKET", "CONFLUENCE", "TOKENS")
}
KINDS = ["fake", "real"] if any(_REAL.values()) else ["fake"]


def real_world() -> World:
    """Real products keep what a test leaves there, so names in the tests carry a random part."""
    if missing := [name for name, value in _REAL.items() if not value]:
        raise ValueError(f"RULE_DESK_CONTRACT_{missing[0]} is not set, but others are")
    workspace = Workspace(
        jira=Site(_REAL["JIRA"]),
        bitbucket=Site(_REAL["BITBUCKET"]),
        confluence=Site(_REAL["CONFLUENCE"]),
    )
    return World(workspace, dict(pair.split("=", 1) for pair in _REAL["TOKENS"].split(",")))
