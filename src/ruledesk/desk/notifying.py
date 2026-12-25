"""Keeps Confluence, Bitbucket and Jira up to date about each change.

The registry remembers what each product has got. So nothing is lost while one of them is down, and
none of them holds up the desk or the others.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from prometheus_client import Counter

from ruledesk.core import messages
from ruledesk.core.change import ApprovalRequest, Change, Check, DeliveryState, Stage, Target
from ruledesk.desk.records import links_of
from ruledesk.ports import (
    Build,
    BuildState,
    Delivery,
    Environment,
    Products,
    Registry,
    Report,
    UnavailableError,
)

log = logging.getLogger(__name__)

FAILURES = Counter("rule_desk_delivery_failures_total", "A product got no update.", ["target"])

CHECK_BUILD, APPROVAL_BUILD = "rule-desk-check", "rule-desk-approval"
"""The builds that a merge has to wait for."""
_JOURNAL_LENGTH = 100
_FIRST_PAUSE_SECONDS, _LONGEST_PAUSE_SECONDS = 10, 600


_WITH_THE_OFFICER = {Stage.APPROVAL, Stage.APPROVED}
"""In every other stage the desk moves the issue on, so a change that comes back needs a new
request."""


class Notifier:
    def __init__(self, products: Products, registry: Registry, production: Environment) -> None:
        self._code = products.code
        self._tracker = products.tracker
        self._wiki = products.wiki
        self._addresses = products.addresses
        self._registry = registry
        self._production = production
        self._shared_pages_are_stale = True  # nobody knows what happened before this process
        self._update: dict[Target, Callable[[Change, DeliveryState], DeliveryState]] = {
            Target.CONFLUENCE: self._update_confluence,
            Target.BITBUCKET: self._update_bitbucket,
            Target.JIRA: self._update_jira,
        }

    def run_once(self) -> None:
        for target in Target:
            self._deliver(target)
        if self._shared_pages_are_stale:
            self._update_shared_pages()
            self._shared_pages_are_stale = False

    def _deliver(self, target: Target) -> None:
        for delivery in self._registry.pending_deliveries(target):
            number = delivery.pull_request
            change = self._registry.change(number)
            if change is None:
                raise LookupError(f"pull request {number} has a delivery and no record")
            try:
                state = self._update[target](change, delivery.state)
            except UnavailableError as error:
                self._put_off(target, delivery, error)
                return  # the next one would not get through either
            except Exception as error:  # noqa: BLE001 - logged below, and the others still get theirs
                self._put_off(target, delivery, error)
            else:
                self._registry.mark_delivered(number, target, change.revision, state)

    def _put_off(self, target: Target, delivery: Delivery, error: Exception) -> None:
        wait = min(_FIRST_PAUSE_SECONDS * 2**delivery.failures, _LONGEST_PAUSE_SECONDS)
        number = delivery.pull_request
        self._registry.mark_failed(number, target, str(error) or repr(error), wait)
        FAILURES.labels(target.value).inc()
        is_a_surprise = not isinstance(error, UnavailableError)
        log.warning("%s got no update about pull request %d, next try in %d s: %s",
                    target.value, number, wait, error,
                    exc_info=error if is_a_surprise else None)  # fmt: skip

    def _links(self, change: Change) -> messages.Links:
        page = self._registry.delivery_state(change.pull_request, Target.CONFLUENCE).page
        return links_of(change, self._addresses, page)

    # --- Confluence

    def _update_confluence(self, change: Change, state: DeliveryState) -> DeliveryState:
        title, blocks = messages.change_page(change, self._links(change))
        page = self._wiki.put_page(title, blocks)
        if change.release is not None:
            self._shared_pages_are_stale = True
        return state.updated(page=page)

    def _update_shared_pages(self) -> None:
        in_force = self._production.in_force()
        if in_force is not None:
            rules = self._production.rules(in_force.digest)
            page = messages.rules_page(rules, in_force)
            self._wiki.put_page(messages.RULES_PAGE, page)
        releases = self._registry.releases(_JOURNAL_LENGTH)
        journal = messages.journal_page([(change, self._links(change)) for change in releases])
        self._wiki.put_page(messages.JOURNAL_PAGE, journal)

    # --- Bitbucket

    def _update_bitbucket(self, change: Change, state: DeliveryState) -> DeliveryState:
        if change.stage is Stage.DECLINED:
            return state  # nobody looks there any more, and it may be deleted
        links = self._links(change)
        url = links.page or links.pull_request
        self._code.show_builds(change.head, _builds(change, url))
        if change.check is None:
            return state
        self._code.show_report(change.head, _report(change.check, url))
        blocks = messages.pull_request_comment(change, change.check, links)
        comment = self._code.comment(change.pull_request, blocks, state.comment)
        return state.updated(comment=comment)

    # --- Jira

    def _update_jira(self, change: Change, state: DeliveryState) -> DeliveryState:
        if change.issue is None:
            return state
        for event in self._registry.events(change.pull_request, after=state.event):
            if event.issue_comment is not None:
                mark = f"rule-desk-{event.id}"
                self._tracker.comment(change.issue, event.issue_comment, mark)
            request = state.approval_request if event.stage in _WITH_THE_OFFICER else None
            state = state.updated(event=event.id, approval_request=request)
        if change.stage is Stage.ROLLED_BACK and state.incident is None:
            state = state.updated(incident=self._report_incident(change, change.issue))
        return self._move_issue(change, change.issue, state)

    def _move_issue(self, change: Change, issue: str, state: DeliveryState) -> DeliveryState:
        """Brings the issue to the status of the stage. The approved status is the one that only a
        risk officer gives, and while they are asked, the issue belongs to them."""
        check = change.check
        if change.stage is Stage.APPROVAL and check is not None and check.why_high:
            request = state.approval_request
            if request is not None and request.subject == check.subject:
                return state
            # An approval counts when it comes later than this, so the desk reads the number first.
            request = ApprovalRequest(subject=check.subject, entry=self._tracker.last_entry(issue))
            self._tracker.move(issue, change.stage)
            return state.updated(approval_request=request)
        if change.stage is not Stage.APPROVED:
            self._tracker.move(issue, change.stage)
        return state

    def _report_incident(self, change: Change, issue: str) -> str:
        if change.release is None:
            raise ValueError(
                f"pull request {change.pull_request} was rolled back and never released"
            )
        title, blocks = messages.incident(change, self._links(change))
        mark = f"rule-desk-release-{change.release.number}"
        return self._tracker.report_incident(issue, title, blocks, mark)


def _builds(change: Change, url: str) -> list[Build]:
    check = change.check
    if check is None:
        checked, result = BuildState.RUNNING, "Перевіряється"
    else:
        checked = BuildState.PASSED if check.passed else BuildState.FAILED
        result = messages.headline(check)
    approved = BuildState.PASSED if messages.is_approved(change) else BuildState.RUNNING
    who = messages.approval_line(change)
    return [
        Build(CHECK_BUILD, "Перевірка правил", checked, result, url),
        Build(APPROVAL_BUILD, "Погодження правил", approved, who, url),
    ]


def _report(check: Check, url: str) -> Report:
    facts: list[tuple[str, str]] = []
    if check.impact is not None and check.policy is not None:
        moved = messages.facts(check.impact, check.policy.replay.days)
        facts = [(what, f"{now} → {after}") for what, now, after in moved]
    return Report(
        title="Перевірка правил",
        passed=check.passed,
        details=messages.headline(check),
        facts=facts,
        problems=check.problems,
        remarks=check.remarks,
        url=url,
    )
