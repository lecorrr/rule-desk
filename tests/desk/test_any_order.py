"""People, the bank, the clock and every kind of fault, in any order that Hypothesis thinks of.

What must hold is checked here without the desk's own words for it: from what Bitbucket, Jira and
the bank's database say afterwards.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import time
from itertools import pairwise

from faults import Killed
from harness import JIRA_STATUSES, LOOPS, Harness, new_harness, rules
from hypothesis import event
from hypothesis import strategies as st
from hypothesis.stateful import (
    RuleBasedStateMachine,
    initialize,
    invariant,
    precondition,
    rule,
)
from in_memory import InMemoryBank
from samples import repository
from world import AUTHOR, OFFICER, REVIEWER

from lab.fakes.jira import APPROVED
from ruledesk.core import messages
from ruledesk.core.change import Stage, Target
from ruledesk.core.flow import InForce
from ruledesk.core.model import KYIV
from ruledesk.desk.deploying import find_drift
from ruledesk.ports import RejectedError, UnavailableError

LIMITS = ("700.00", "1 000.00", "2 000.00", "9 000.00", "20 000.00", "90 000.00")
RISKY = ("20 000.00", "90 000.00")
"""The policy wants a risk officer for payments above 10 000.00."""


@dataclass
class Proposal:
    """What the test itself knows about a pull request."""

    limit: str
    is_urgent: bool
    changed_at: int
    """The step at which its last commit was made."""
    risk_approved_at: int = -1


@dataclass
class Checked:
    """How far the history of production has been looked at."""

    switches: int = 1
    by_hand: set[int] = field(default_factory=set)


class AnyOrder(RuleBasedStateMachine):
    def __init__(self) -> None:
        super().__init__()
        self.harness: Harness = new_harness()
        self.proposals: dict[int, Proposal] = {}
        self.checked = Checked()
        self.step = 0

    @initialize(limits=st.lists(st.sampled_from(LIMITS), max_size=2), parts=st.integers(0, 4))
    def starts_in_the_middle(self, limits: list[str], parts: int) -> None:
        """The way to production is long, and chance alone hardly ever finds it."""
        for choice, limit in enumerate(limits):
            self.propose(limit, is_urgent=False)
            self.everybody_does_their_part(choice, parts)

    # --- people

    def _number(self, choice: int) -> int:
        return sorted(self.proposals)[choice % len(self.proposals)]

    @precondition(lambda self: len(self.proposals) < 4)
    @rule(limit=st.sampled_from(LIMITS), is_urgent=st.sampled_from([False, False, True]))
    def propose(self, limit: str, is_urgent: bool) -> None:
        self.step += 1
        files = repository(limit) | {"README.md": f"Слова {self.step}"}
        number = self.harness.propose(files, labels=("emergency",) if is_urgent else ())
        self.proposals[number] = Proposal(limit, is_urgent, self.step)

    @precondition(lambda self: self.proposals)
    @rule(choice=st.integers(0, 9), limit=st.sampled_from(LIMITS))
    def bring_up_to_date(self, choice: int, limit: str) -> None:
        """Merges the main branch into the branch, and changes its mind about the limit."""
        self.step += 1
        number = self._number(choice)
        proposal = self.proposals[number]
        if self.harness.bitbucket.pull_requests[number].state == "MERGED":
            return
        self.harness.catch_up(number, {"rules.yaml": repository(limit)["rules.yaml"]})
        proposal.limit, proposal.changed_at = limit, self.step

    @precondition(lambda self: self.proposals)
    @rule(choice=st.integers(0, 9))
    def approve(self, choice: int) -> None:
        self._if_allowed(self.harness.approve, self._number(choice), state="OPEN")

    @precondition(lambda self: self.proposals)
    @rule(choice=st.integers(0, 9))
    def withdraw_approval(self, choice: int) -> None:
        self._if_allowed(
            lambda number: self.harness.person(REVIEWER).approve(number, "UNAPPROVED"),
            self._number(choice),
            state="OPEN",
        )

    @precondition(lambda self: self.proposals)
    @rule(choice=st.integers(0, 9))
    def approve_risk(self, choice: int) -> None:
        self.step += 1
        number = self._number(choice)
        issue = f"RULE-{list(self.proposals).index(number) + 1}"
        with suppress(LookupError):  # Jira offers this move only while it is asked for
            self.harness.person(OFFICER).approve_issue(issue)
            self.proposals[number].risk_approved_at = self.step

    @precondition(lambda self: self.proposals)
    @rule(choice=st.integers(0, 9))
    def merge(self, choice: int) -> None:
        self._if_allowed(self.harness.merge, self._number(choice), state="OPEN")

    @precondition(lambda self: self.proposals)
    @rule(choice=st.integers(0, 9))
    def merge_past_the_desk(self, choice: int) -> None:
        required, self.harness.bitbucket.required_builds = (
            self.harness.bitbucket.required_builds,
            [],
        )
        self._if_allowed(self.harness.merge, self._number(choice), state="OPEN")
        self.harness.bitbucket.required_builds = required

    @precondition(lambda self: self.proposals)
    @rule(choice=st.integers(0, 9))
    def decline(self, choice: int) -> None:
        self._if_allowed(self.harness.person(AUTHOR).decline, self._number(choice), state="OPEN")

    @precondition(lambda self: self.proposals)
    @rule(choice=st.integers(0, 9))
    def reopen(self, choice: int) -> None:
        self._if_allowed(self.harness.person(AUTHOR).reopen, self._number(choice), state="DECLINED")

    @precondition(lambda self: self.proposals)
    @rule(choice=st.integers(0, 9), parts=st.integers(1, 4))
    def everybody_does_their_part(self, choice: int, parts: int) -> None:
        for part in (
            lambda: (self.approve(choice), self.approve_risk(choice)),
            lambda: self.merge(choice),
            lambda: self.documents_come(on_test=True, amount=50_000),
            lambda: self.documents_come(on_test=False, amount=50_000),
        )[:parts]:
            self.the_desk_runs()
            part()
        self.the_desk_runs()

    def _if_allowed(self, act: Callable[[int], object], number: int, state: str) -> None:
        if self.harness.bitbucket.pull_requests[number].state == state:
            with suppress(RejectedError):  # a conflict, a build that is missing, the own change
                act(number)

    # --- the bank and the clock

    @rule(minutes=st.sampled_from([1, 11, 61, 61, 180, 17 * 60]))
    def time_passes(self, minutes: int) -> None:
        self.harness.clock.forward(minutes=minutes)

    @rule(on_test=st.booleans(), amount=st.sampled_from([50_000, 150_000, 950_000, 1_500_000]))
    def documents_come(self, on_test: bool, amount: int) -> None:
        self.harness.documents(
            self.harness.test if on_test else self.harness.production, *[amount] * 3
        )

    @rule()
    def a_document_waits(self) -> None:
        self.harness.production.send(self.harness.document())

    @precondition(lambda self: _now_in(self.harness.production).release is not None)
    @rule()
    def a_person_rolls_back(self) -> None:
        now = _now_in(self.harness.production)
        assert now.release is not None
        before = self.harness.production.rules(self.harness.production.switches()[-2].digest)
        self.harness.production.roll_back(now.release, before, now.digest, "людина вирішила")

    @rule(limit=st.sampled_from(("300.00", "400.00")))
    def a_person_switches_past_the_desk(self, limit: str) -> None:
        production = self.harness.production
        number = 1_000 + len(production.switches())
        production.roll_out(number, rules(limit), _now_in(production).digest, "вручну")
        self.checked.by_hand.add(number)

    # --- the desk and its faults

    @rule(loop=st.sampled_from(["reviewer", "reviewer", "deployer", "deployer", "notifier"]))
    def one_loop_runs(self, loop: str) -> None:
        with suppress(UnavailableError):
            try:
                getattr(self.harness.desk, loop).run_once()
            except Killed:
                self.harness.start_desk()

    @rule()
    def the_desk_runs(self) -> None:
        for loop in LOOPS * 2:
            self.one_loop_runs(loop)

    @rule(writes=st.integers(1, 12))
    def will_be_killed(self, writes: int) -> None:
        self.harness.faults.kill_after = len(self.harness.faults.writes) + writes

    @rule(name=st.sampled_from(["Jira", "Bitbucket", "Confluence"]))
    def a_product_goes_down(self, name: str) -> None:
        self.harness.connections[name].is_down = True

    @rule()
    def all_products_are_up(self) -> None:
        for connection in self.harness.connections.values():
            connection.is_down = False

    @rule(name=st.sampled_from(["Jira", "Bitbucket", "Confluence"]), after=st.integers(0, 6))
    def an_answer_gets_lost(self, name: str, after: int) -> None:
        coming = iter([False] * after + [True])
        self.harness.connections[name].loses_answer = lambda: next(coming, False)

    # --- what must never happen

    @invariant()
    def production_has_only_what_was_approved(self) -> None:
        switches = self.harness.production.switches()
        for before, now in pairwise(switches):
            if now.switch > self.checked.switches:
                self.checked.switches = now.switch
                self._look_at(before, now)

    def _look_at(self, before: InForce, now: InForce) -> None:
        if now.rolled_back is not None:
            switches = self.harness.production.switches()
            rolled_out = next(one for one in switches if one.release == now.rolled_back)
            assert before.release == now.rolled_back
            assert now.digest == switches[rolled_out.switch - 2].digest, "not the rules before it"
            return
        if now.release in self.checked.by_hand:
            return
        found = [n for n in self.proposals if self._merged_rules(n) == now.digest]
        good = [number for number in found if self._may_be_in_force(number, now)]
        assert good, f"nobody approved {now}: {found}"

    @invariant()
    def the_desk_knows_its_own_rules(self) -> None:
        """No false alarm, whatever got lost on the way, and no silence about rules of others."""
        production = self.harness.production
        now, first = _now_in(production), production.switches()[0]
        drift = find_drift(self.harness.registry, production)
        if not self.checked.by_hand:
            assert drift is None
        good = {first.digest, *map(self._merged_rules, self.proposals)}
        if now.digest not in good:
            assert drift == now
            event("rules of others are in force")

    def _merged_rules(self, number: int) -> str | None:
        pull_request = self.harness.bitbucket.pull_requests[number]
        if pull_request.merge_commit is None:
            return None
        return rules(self.proposals[number].limit).digest

    def _may_be_in_force(self, number: int, now: InForce) -> bool:
        pull_request, proposal = (
            self.harness.bitbucket.pull_requests[number],
            self.proposals[number],
        )
        has_reviewer = pull_request.reviews.get(REVIEWER) == ("APPROVED", pull_request.head)
        needs_officer = proposal.limit in RISKY or proposal.is_urgent
        has_officer = proposal.risk_approved_at > proposal.changed_at
        at = now.since.astimezone(KYIV)
        in_window = at.weekday() < 5 and time(10) <= at.time() < time(16)
        return (
            has_reviewer
            and (has_officer or not needs_officer)
            and (in_window or proposal.is_urgent)
        )

    @invariant()
    def one_release_is_under_watch(self) -> None:
        assert len(self.harness.registry.changes({Stage.WATCH})) <= 1

    # --- how it ends

    def teardown(self) -> None:
        """No more faults. Everything comes to rest, and everybody knows the same."""
        harness = self.harness
        harness.faults.kill_after = None
        for connection in harness.connections.values():
            connection.is_down, connection.loses_answer = False, lambda: False
        harness.start_desk()
        harness.clock.forward(minutes=11)  # as long as the longest pause between two tries
        harness.run()
        self.production_has_only_what_was_approved()
        pages = {page.title: page.body for page in harness.confluence.pages.values()}
        for number in self.proposals:
            change = harness.registry.change(number)
            if change is None:
                state = harness.bitbucket.pull_requests[number].state
                assert state != "OPEN", "the desk overlooked it"
                continue
            event(f"a change ended as {change.stage}")
            line = messages.status_line(change)
            assert line.replace("'", "&#x27;") in pages[f"Зміна правил, пул-реквест №{number}"]
            assert change.issue is not None
            status = harness.jira.issue(change.issue).status
            if change.stage is not Stage.APPROVED:
                assert status in (JIRA_STATUSES[change.stage], APPROVED), (status, line)
            for target in Target:
                assert harness.registry.pending_deliveries(target) == []
        for issue in harness.jira.issues.values():
            comments = [comment["body"] for comment in issue.comments]
            assert len(comments) == len(set(comments)), "a comment was written twice"
        in_force = _now_in(harness.production)
        assert in_force.digest[:12] in pages[messages.RULES_PAGE]


def _now_in(bank: InMemoryBank) -> InForce:
    found = bank.in_force()
    assert found is not None
    return found


TestAnyOrder = AnyOrder.TestCase
