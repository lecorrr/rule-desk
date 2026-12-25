"""`policy.yaml`: who may approve what, when production may change, how a rollout is judged.

The file lies beside the rules and changes the same way they do. The desk always reads it from the
main branch, so a pull request cannot loosen the policy that applies to itself.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Self

from pydantic import AfterValidator, Field, model_validator

from ruledesk.core.model import (
    KYIV,
    WEEKDAYS,
    HoursText,
    Kopiykas,
    Strict,
    Title,
    Weekdays,
    refuse,
)

_FAR = timedelta(days=366)

Login = Annotated[str, Field(min_length=1, max_length=100), AfterValidator(str.casefold)]
Logins = Annotated[frozenset[Login], Field(min_length=1)]


class Window(Strict):
    days: Weekdays
    hours: HoursText


class Freeze(Strict):
    """Days without rollouts, both ends included."""

    first: date
    last: date
    title: Title

    @model_validator(mode="after")
    def _in_order(self) -> Self:
        if self.first > self.last:
            raise refuse("freeze", "first має бути не пізніше за last")
        return self


class ReplayPolicy(Strict):
    days: Annotated[int, Field(ge=1, le=92)]
    documents: Annotated[int, Field(ge=1)]
    """A forecast from fewer documents says too little to rely on."""


class HighImpact(Strict):
    """A risk officer has to approve when any of these is exceeded."""

    changed_percent: Annotated[float, Field(ge=0, le=100, allow_inf_nan=False)]
    newly_posted_per_day: Kopiykas
    payment_without_person: Kopiykas


class TestPolicy(Strict):
    __test__ = False  # not a test, whatever pytest makes of the name

    documents: Annotated[int, Field(ge=1)]


class WatchPolicy(Strict):
    minutes: Annotated[int, Field(ge=1, le=7 * 24 * 60)]
    documents: Annotated[int, Field(ge=1)]
    slack_percent: Annotated[int, Field(ge=0, le=1000)]
    """How far above the worst stretch of the forecast is still no surprise."""
    slack_documents: Annotated[int, Field(ge=0)]
    waiting_minutes: Annotated[int, Field(ge=1)]
    """A document that waits longer than this for a decision means that the engine is stuck."""


class Policy(Strict):
    reviewers: Logins
    risk_officers: Logins
    replay: ReplayPolicy
    high_impact: HighImpact
    windows: Annotated[tuple[Window, ...], Field(min_length=1)]
    freezes: tuple[Freeze, ...] = ()
    test: TestPolicy
    watch: WatchPolicy

    # --- impact

    # --- time

    def next_opening(self, now: datetime) -> datetime | None:
        """`now` if production may change now, else when it may. None: not within a year."""
        local = now.astimezone(KYIV)
        for offset in range(_FAR.days):
            day = local.date() + timedelta(days=offset)
            if self.freeze_on(day):
                continue
            for start, end in self._windows_on(day):
                if now < end:
                    return max(now, start)
        return None

    def freeze_on(self, day: date) -> Freeze | None:
        return next((freeze for freeze in self.freezes if freeze.first <= day <= freeze.last), None)

    def _windows_on(self, day: date) -> Iterable[tuple[datetime, datetime]]:
        weekday = WEEKDAYS[day.weekday()]
        hours = [window.hours for window in self.windows if weekday in window.days]
        for span in sorted(hours, key=lambda span: span.start):
            start, end = (datetime.combine(day, moment, KYIV) for moment in (span.start, span.end))
            yield start.astimezone(UTC), end.astimezone(UTC)
