"""The one way in which the desk writes down how a change moved on."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any

from ruledesk.core import messages
from ruledesk.core.change import Change, Target
from ruledesk.core.flow import MoveTo
from ruledesk.ports import Addresses, Registry

log = logging.getLogger(__name__)


class Records:
    def __init__(
        self,
        registry: Registry,
        addresses: Addresses,
        on_change: Callable[[], None],
        now: Callable[[], datetime],
    ) -> None:
        self._registry = registry
        self._addresses = addresses
        self._on_change = on_change
        self._now = now

    def move(self, change: Change, to: MoveTo, **fields: Any) -> Change:
        """Writes down where the change stands now, unless the record says exactly that already."""
        after = change.updated(stage=to.stage, waiting_for=to.waiting_for, **fields)
        if after == change and change.revision > 0:
            return change
        after = after.updated(updated_at=self._now())
        before = change if change.revision > 0 else None
        page = self._registry.delivery_state(change.pull_request, Target.CONFLUENCE).page
        comment = messages.issue_comment(before, after, links_of(after, self._addresses, page))
        summary = messages.status_line(after)
        saved = self._registry.save(after, summary, comment)
        log.info("pull request %d: %s", saved.pull_request, summary, extra=_log_fields(saved))
        self._on_change()
        return saved

    def new_change(self, pull_request: int, title: str, author: str, head: str) -> Change:
        """The record of a change that the desk did not know. Not written down yet."""
        now = self._now()
        return Change(
            pull_request=pull_request,
            issue=None,
            title=title,
            author=author,
            head=head,
            opened_at=now,
            updated_at=now,
        )


def links_of(change: Change, addresses: Addresses, page: str | None) -> messages.Links:
    return messages.Links(
        pull_request=addresses.pull_request(change.pull_request),
        issue=addresses.issue(change.issue) if change.issue else None,
        page=addresses.page(page) if page else None,
    )


def _log_fields(change: Change) -> Mapping[str, object]:
    """What one searches the log by."""
    return {
        "pull_request": change.pull_request,
        "issue": change.issue,
        "stage": change.stage.value,
        "release": change.release.number if change.release else None,
    }
