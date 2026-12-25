"""`policy.yaml`: who may approve what, when production may change, how a rollout is judged.

The file lies beside the rules and changes the same way they do. The desk always reads it from the
main branch, so a pull request cannot loosen the policy that applies to itself.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Self

from pydantic import AfterValidator, Field, model_validator

from ruledesk.core.lint import Ceiling, RaisedDay, is_higher
from ruledesk.core.model import (
    KYIV,
    WEEKDAYS,
    HoursText,
    Kopiykas,
    Strict,
    Title,
    Weekdays,
    money,
    refuse,
)
from ruledesk.core.replay import Comparison
from ruledesk.core.text import documents, number

POLICY_FILE = "policy.yaml"
POLICY_CHANGES = f"змінює {POLICY_FILE}, тобто самі правила погодження"
_FAR = timedelta(days=366)

Login = Annotated[str, Field(min_length=1, max_length=100), AfterValidator(str.casefold)]
Logins = Annotated[frozenset[Login], Field(min_length=1)]


def _is_none(value: object) -> bool:
    """A record without what is new here can be read by the version before."""
    return value is None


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
    client_day_without_person: Kopiykas | None = Field(default=None, exclude_if=_is_none)
    """What a rule may post for one client in one day. None: the policy does not ask."""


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

    def why_high(self, impact: Impact) -> tuple[str, ...]:
        """The reasons why a risk officer has to approve. Empty: a second engineer is enough."""
        limits, forecast = self.high_impact, impact.forecast
        reasons = []
        if impact.is_emergency:
            reasons.append("термінова зміна: піде в прод поза вікном")
        if impact.policy_changes:
            reasons.append(POLICY_CHANGES)
        if forecast.documents.count < self.replay.documents:
            reasons.append(
                f"замало історії для прогнозу: {documents(forecast.documents.count)} "
                f"із потрібних {number(self.replay.documents)}"
            )
        changed = percent(forecast.changed.count, forecast.documents.count)
        if changed > limits.changed_percent:
            reasons.append(
                f"інакше вирішується {changed:.2f}% документів, межа {limits.changed_percent:g}%"
            )
        per_day = forecast.newly_posted.amount // (impact.days or self.replay.days)
        if per_day > limits.newly_posted_per_day:
            reasons.append(
                f"без людини проходитиме ще {money(per_day)} на день, "
                f"межа {money(limits.newly_posted_per_day)}"
            )
        if is_higher(impact.after.payment, impact.before.payment) and is_higher(
            impact.after.payment, limits.payment_without_person
        ):
            most = (
                "будь-яка сума"
                if impact.after.payment is None
                else f"до {money(impact.after.payment)}"
            )
            reasons.append(
                f"одним платежем без людини зможе пройти {most}, "
                f"межа {money(limits.payment_without_person)}"
            )
        return (*reasons, *self._why_a_day_is_high(impact.raised_day))

    def _why_a_day_is_high(self, raised: RaisedDay | None) -> tuple[str, ...]:
        """One payment can be small, and a client can send any number of them. The last month does
        not show it when nobody came near the limit that is taken away."""
        limit = self.high_impact.client_day_without_person
        if raised is None or limit is None or not is_higher(raised.most, limit):
            return ()
        most = "скільки завгодно" if raised.most is None else f"до {money(raised.most)}"
        return (
            f"за правилом «{raised.rule}» один клієнт зможе провести без людини {most} на день, "
            f"межа {money(limit)}",
        )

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


class Impact(Strict):
    """What a change does: to the past month, and at the very most."""

    forecast: Comparison
    before: Ceiling
    after: Ceiling
    policy_changes: bool = False
    is_emergency: bool = False
    days: Annotated[int, Field(ge=1)] | None = Field(default=None, exclude_if=_is_none)
    """The days of the forecast, where the bank has less history than the policy replays."""
    raised_day: RaisedDay | None = Field(default=None, exclude_if=_is_none)


def percent(part: int, whole: int) -> float:
    return 100 * part / whole if whole else 0.0
