"""The verdict on a rollout: keep it, roll it back, or look again later.

The forecast sets a budget. In the hours of a watch, no more may change than changed in the worst
stretch of as many hours in the replayed month, plus the slack that the policy allows. Clients send
documents in bursts (a payroll file is five hundred at once) and the month already holds bursts.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from math import ceil

from ruledesk.core.model import money
from ruledesk.core.policy import WatchPolicy
from ruledesk.core.replay import Comparison, Tally, worst_stretch
from ruledesk.core.text import documents


class Verdict(StrEnum):
    WAIT = "wait"
    KEEP = "keep"
    ROLL_BACK = "roll_back"


@dataclass(frozen=True, slots=True)
class Observation:
    """Production since the rollout."""

    since: datetime
    now: datetime
    comparison: Comparison
    """The rules before with what was really decided, over documents decided since the rollout."""
    first_submitted: datetime | None
    """The oldest of those documents. Some may have been waiting when the rules changed."""
    oldest_waiting: datetime | None
    """When the oldest document that still has no decision could first have been decided."""


@dataclass(frozen=True, slots=True)
class Judgement:
    verdict: Verdict
    reasons: tuple[str, ...]


def judge(policy: WatchPolicy, forecast: Comparison, observed: Observation) -> Judgement:
    surprises = _surprises(policy, forecast, observed)
    if surprises:
        return Judgement(Verdict.ROLL_BACK, tuple(surprises))
    decided = observed.comparison.documents.count
    missing = []
    watched_seconds = (observed.now - observed.since).total_seconds()
    if (left := policy.minutes * 60 - watched_seconds) > 0:
        missing.append(f"ще {ceil(left / 60)} хв")
    if decided < policy.documents:
        missing.append(f"ще {documents(policy.documents - decided)}")
    return Judgement(Verdict.WAIT if missing else Verdict.KEEP, tuple(missing))


def _surprises(policy: WatchPolicy, forecast: Comparison, observed: Observation) -> list[str]:
    found = []
    comparison = observed.comparison
    if comparison.unproven:
        found.append(f"рушій вирішив не за правилами: {documents(comparison.unproven)}")
    if observed.oldest_waiting is not None:
        waited = observed.now - observed.oldest_waiting
        if waited > timedelta(minutes=policy.waiting_minutes):
            found.append(f"документи не вирішуються вже {int(waited.total_seconds() // 60)} хв")
    started = min(observed.since, observed.first_submitted or observed.since)
    hours = _clock_hours(started, observed.now)
    for name, what in (
        ("loosened", "пропущено м'якше, ніж раніше"),
        ("tightened", "зупинено суворіше, ніж раніше"),
    ):
        so_far = sum(getattr(comparison, name).values(), Tally())
        found += _over_budget(policy, so_far, worst_stretch(getattr(forecast, name), hours), what)
    return found


def _over_budget(policy: WatchPolicy, so_far: Tally, worst: Tally, what: str) -> list[str]:
    factor = 100 + policy.slack_percent
    count = worst.count * factor // 100 + policy.slack_documents
    if so_far.count <= policy.slack_documents:
        return []  # a handful of documents is not yet a pattern, whatever they are worth
    if so_far.count > count:
        return [f"{what}: {documents(so_far.count)}, прогноз допускав {count}"]
    amount = worst.amount * factor // 100
    if so_far.amount > amount:
        return [f"{what}: {money(so_far.amount)}, прогноз допускав {money(amount)}"]
    return []


def _clock_hours(start: datetime, end: datetime) -> int:
    """How many hours of the clock a stretch of time touches."""
    first = start.replace(minute=0, second=0, microsecond=0)
    return int((end - first).total_seconds() // 3600) + 1
