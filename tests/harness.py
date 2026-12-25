"""The desk with everything around it in memory: two environments, three products and people."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field, replace
from datetime import timedelta
from typing import Any

from faults import Faults, FaultyTransport, with_faults
from in_memory import Clock, InMemoryBank, InMemoryRegistry
from samples import document, repository
from world import AUTHOR, DESK, OFFICER, REVIEWER, World, fake_world

from lab.fakes.bitbucket import Bitbucket as FakeBitbucket
from lab.fakes.confluence import HOME
from lab.fakes.confluence import Confluence as FakeConfluence
from lab.fakes.jira import STATUSES
from lab.fakes.jira import Issue as FakeIssue
from lab.fakes.jira import Jira as FakeJira
from lab.fakes.repository import MAIN
from lab.people import Person
from ruledesk.adapters.addresses import WebAddresses
from ruledesk.adapters.bitbucket import Bitbucket
from ruledesk.adapters.confluence import Confluence
from ruledesk.adapters.jira import Jira, Project
from ruledesk.adapters.rest import Rest
from ruledesk.core.change import Change, Stage, Target
from ruledesk.core.model import Action, Decision, Document, RuleSet
from ruledesk.core.reading import read_rules
from ruledesk.desk.notifying import APPROVAL_BUILD, CHECK_BUILD
from ruledesk.desk.service import Bank, Desk
from ruledesk.ports import Products, UnavailableError

INCIDENT = "Інцидент"
JIRA_STATUSES = {
    Stage.CHECKING: STATUSES[0],
    Stage.APPROVAL: STATUSES[1],
    Stage.APPROVED: STATUSES[2],
    Stage.TEST: STATUSES[3],
    Stage.SCHEDULED: STATUSES[4],
    Stage.WATCH: STATUSES[5],
    Stage.DONE: STATUSES[6],
    Stage.ROLLED_BACK: STATUSES[7],
    Stage.DECLINED: STATUSES[8],
    Stage.ABORTED: STATUSES[8],
}
ADDRESSES = WebAddresses(
    jira="https://jira.example",
    bitbucket="https://git.example",
    confluence="https://wiki.example",
    project="RULES",
    repository="posting",
)
LOOPS = ("reviewer", "deployer", "notifier")
AMOUNTS = (50_000, 90_000, 150_000, 250_000, 900_000)
"""The documents of an ordinary day, in kopiykas. Every limit in the tests meets some of them."""


def rules(limit: str = "1 000.00") -> RuleSet:
    return read_rules(repository(limit))


@dataclass(slots=True)
class Harness:
    clock: Clock
    world: World
    jira: FakeJira
    bitbucket: FakeBitbucket
    confluence: FakeConfluence
    test: InMemoryBank
    production: InMemoryBank
    registry: InMemoryRegistry
    faults: Faults = field(default_factory=Faults)
    connections: dict[str, FaultyTransport] = field(init=False)
    desk: Desk = field(init=False)
    running_loop: str = ""

    def __post_init__(self) -> None:
        products = (self.jira, self.bitbucket, self.confluence)
        self.connections = {one.name: FaultyTransport(one, self.faults) for one in products}
        self.start_desk()

    def start_desk(self) -> None:
        """Also what a restart does: whatever the program had in its own memory is gone."""
        workspace = self.world.workspace
        products = Products(
            code=Bitbucket(self._rest("Bitbucket"), *workspace.repository, main_branch="main"),
            tracker=Jira(self._rest("Jira"), Project("RULE", JIRA_STATUSES, "emergency", INCIDENT)),
            wiki=Confluence(self._rest("Confluence"), workspace.space, HOME),
            addresses=ADDRESSES,
        )
        production = with_faults(self.production, self.faults)
        bank = Bank(with_faults(self.test, self.faults), production, production)
        self.desk = Desk(products, with_faults(self.registry, self.faults), bank, now=self.clock)

    def _rest(self, name: str) -> Rest:
        url = f"http://{name.casefold()}.example"
        return Rest(name, url, self.world.tokens[DESK], self.connections[name])

    # --- what the desk does

    def run(self) -> None:
        """The loops run until nothing changes any more."""
        for _ in range(30):
            before = self._fingerprint()
            self.run_once()
            if self._fingerprint() == before:
                return
        raise AssertionError("the desk does not come to rest")

    def run_once(self) -> None:
        for loop in LOOPS:
            self.running_loop = loop
            getattr(self.desk, loop).run_once()

    def _fingerprint(self) -> object:
        return (
            self.registry.fingerprint(),
            [bank.in_force() for bank in (self.test, self.production)],
            [page.version for page in self.confluence.pages.values()],
        )

    def try_to_run(self) -> None:
        """The same as `run` while a product is down: one loop may fail, and the others go on."""
        for _ in range(5):
            for loop in LOOPS:
                with suppress(UnavailableError):
                    getattr(self.desk, loop).run_once()

    @contextmanager
    def down(self, *products: str) -> Iterator[None]:
        """These products do not answer the desk. People can still use them."""
        for name in products:
            self.connections[name].is_down = True
        try:
            yield
        finally:
            for name in products:
                self.connections[name].is_down = False

    # --- where things stand

    def change(self, number: int) -> Change:
        change = self.registry.change(number)
        assert change is not None
        return change

    def stage(self, number: int) -> Stage:
        return self.change(number).stage

    def issue(self, number: int) -> FakeIssue:
        """The issue of a pull request."""
        key = self.change(number).issue
        assert key is not None
        return self.jira.issue(key)

    def incident(self, number: int) -> FakeIssue:
        key = self.registry.delivery_state(number, Target.JIRA).incident
        assert key is not None
        return self.jira.issue(key)

    def builds(self, number: int) -> dict[str, str]:
        """The builds of the head of a pull request, by the last part of their key."""
        builds = self.bitbucket.builds.get(self.bitbucket.pull_requests[number].head, {})
        return {key.rpartition("-")[2]: build["state"] for key, build in builds.items()}

    # --- what people do

    def person(self, login: str) -> Person:
        return self.world.person(login)

    def propose(
        self, files: Mapping[str, str], title: str = "Підняти ліміт", labels: tuple[str, ...] = ()
    ) -> int:
        author = self.person(AUTHOR)
        issue = author.open_issue(title, labels=labels)
        return author.propose(f"{issue} {title}", issue.casefold(), files)

    def catch_up(self, number: int, files: Mapping[str, str]) -> None:
        """The author merges the main branch into theirs, and leaves these files there."""
        git, branch = self.bitbucket.git, self.bitbucket.pull_requests[number].branch
        heads = [git.branches[name] for name in (branch, MAIN)]
        merged = dict(git.commits[git.branches[MAIN]].files) | dict(files)
        self.bitbucket.commit(branch, merged, "Разом з основною", AUTHOR, *heads)

    def approve(self, number: int) -> None:
        self.person(REVIEWER).approve(number)

    def approve_risk(self, number: int) -> None:
        self.person(OFFICER).approve_issue(self.issue(number).key)

    def merge(self, number: int) -> None:
        self.person(AUTHOR).merge(number)

    def commit_to_main(self, files: Mapping[str, str]) -> None:
        """What somebody with enough rights can do: no pull request, no builds, no approval."""
        merged = dict(self.bitbucket.files_at(MAIN)) | dict(files)
        self.bitbucket.commit(MAIN, merged, "Напряму", AUTHOR)

    # --- what happens in the bank

    def documents(self, bank: InMemoryBank, *amounts: int, **fields: Any) -> None:
        """Documents that come in now and get their decisions."""
        with self.faults.lock:
            bank.send(*(self.document(amount=amount, **fields) for amount in amounts or AMOUNTS))
            bank.decide_all()

    def document(self, **fields: Any) -> Document:
        """Every document has a client of its own, unless it says otherwise."""
        number = len(self.production.documents) + len(self.test.documents)
        defaults = {
            "client_code": f"{20_000_000 + number}",
            "submitted_at": self.clock.at - timedelta(minutes=1),
        }
        return document(**defaults | fields)

    @staticmethod
    def falsify(bank: InMemoryBank) -> None:
        """The latest decision becomes one that the rules do not give."""
        *_, past = bank.history.values()
        other = Action.REJECT if past[-1].decision.action is not Action.REJECT else Action.POST
        past[-1] = replace(past[-1], decision=Decision(other, "small"))

    # --- the whole way

    def advance(self, number: int, to: Stage) -> None:
        """The ordinary way of a change that somebody proposed, as far as this stage."""
        steps: list[tuple[Stage, Callable[[], None]]] = [
            (Stage.APPROVAL, lambda: self.approve(number)),
            (Stage.APPROVED, lambda: self.merge(number)),
            (Stage.TEST, lambda: self.documents(self.test)),
            (Stage.SCHEDULED, lambda: None),
            (Stage.WATCH, self._quiet_hours),
        ]
        self.run()
        for at, act in steps:
            if self.stage(number) is to:
                return
            if self.stage(number) is at:
                act()
                self.run()
        assert self.stage(number) is to, self.change(number).waiting_for

    def _quiet_hours(self) -> None:
        self.documents(self.production, 50_000, 50_000, 50_000)
        self.clock.forward(minutes=61)


def new_harness() -> Harness:
    """Three days of history under the first rules, and nobody has asked for anything yet."""
    world = fake_world(repository())
    assert world.fakes is not None
    jira, bitbucket, confluence = world.fakes
    bitbucket.required_builds.append({"buildParentKeys": [CHECK_BUILD, APPROVAL_BUILD]})
    clock = Clock()
    test, production = InMemoryBank(clock), InMemoryBank(clock)
    clock.forward(days=-3)
    for bank in (test, production):
        bank.start(rules(), "перші правила")
    harness = Harness(
        clock=clock,
        world=world,
        jira=jira,
        bitbucket=bitbucket,
        confluence=confluence,
        test=test,
        production=production,
        registry=InMemoryRegistry(clock),
    )
    for _ in range(3):
        harness.documents(production)
        clock.forward(days=1)
    return harness
