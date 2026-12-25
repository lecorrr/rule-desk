from dataclasses import replace
from datetime import datetime, timedelta

import pytest
from samples import NOON

from ruledesk.core.policy import WatchPolicy
from ruledesk.core.replay import Comparison, Hour, Tally
from ruledesk.core.watching import Observation, Verdict, judge

HOUR = timedelta(hours=1)
POLICY = WatchPolicy(
    minutes=120, documents=100, slack_percent=50, slack_documents=5, waiting_minutes=10
)
# in the worst two hours of the month 20 documents worth 1000 kopiykas were let through
FORECAST = Comparison(
    documents=Tally(count=50_000),
    hours=(
        Hour(start=NOON - 50 * HOUR, loosened=Tally(count=12, amount=100)),
        Hour(start=NOON - 49 * HOUR, loosened=Tally(count=8, amount=900)),
        Hour(start=NOON - 10 * HOUR, loosened=Tally(count=15, amount=200)),
    ),
)


def observed(
    *,
    minutes: float = 30,
    documents: int = 200,
    loosened: Tally | None = None,
    tightened: Tally | None = None,
    unproven: int = 0,
    first_submitted: datetime | None = NOON,
    oldest_waiting: datetime | None = None,
) -> Observation:
    hour = Hour(start=NOON, loosened=loosened or Tally(), tightened=tightened or Tally())
    return Observation(
        since=NOON,
        now=NOON + timedelta(minutes=minutes),
        comparison=Comparison(documents=Tally(count=documents), unproven=unproven, hours=(hour,)),
        first_submitted=first_submitted,
        oldest_waiting=oldest_waiting,
    )


@pytest.mark.parametrize(
    ("production", "verdict", "reason"),
    [
        (observed(minutes=0), Verdict.WAIT, "ще 120 хв"),
        (observed(minutes=119.99, documents=100), Verdict.WAIT, "ще 1 хв"),
        (observed(minutes=120, documents=99), Verdict.WAIT, "ще 1 документ"),
        (observed(minutes=120, documents=100), Verdict.KEEP, None),
        # one hour: the worst single hour had 15 documents, half as much again and 5 more make 27
        (observed(loosened=Tally(count=27, amount=1)), Verdict.WAIT, None),
        (
            observed(loosened=Tally(count=28, amount=1)),
            Verdict.ROLL_BACK,
            "пропущено м'якше, ніж раніше: 28 документів, прогноз допускав 27",
        ),
        # two hours: 20 documents, so 35
        (observed(minutes=60, loosened=Tally(count=35)), Verdict.WAIT, None),
        (
            observed(minutes=60, loosened=Tally(count=36)),
            Verdict.ROLL_BACK,
            "пропущено м'якше, ніж раніше: 36 документів, прогноз допускав 35",
        ),
        (observed(loosened=Tally(count=6, amount=1_350)), Verdict.WAIT, None),
        (
            observed(loosened=Tally(count=6, amount=1_351)),
            Verdict.ROLL_BACK,
            "пропущено м'якше, ніж раніше: 13.51 грн, прогноз допускав 13.50 грн",
        ),
        (observed(loosened=Tally(count=5, amount=99_999)), Verdict.WAIT, None),
        # nothing at all was forecast to become stricter
        (observed(tightened=Tally(count=5)), Verdict.WAIT, None),
        (
            observed(tightened=Tally(count=6)),
            Verdict.ROLL_BACK,
            "зупинено суворіше, ніж раніше: 6 документів, прогноз допускав 5",
        ),
        (observed(unproven=1), Verdict.ROLL_BACK, "рушій вирішив не за правилами: 1 документ"),
        (observed(oldest_waiting=NOON + timedelta(minutes=20)), Verdict.WAIT, None),
        (
            observed(oldest_waiting=NOON + timedelta(minutes=19)),
            Verdict.ROLL_BACK,
            "документи не вирішуються вже 11 хв",
        ),
        # a surprise rolls the change back even when its time is over
        (
            observed(minutes=500, unproven=2),
            Verdict.ROLL_BACK,
            "рушій вирішив не за правилами: 2 документи",
        ),
    ],
)
def test_the_verdict(production: Observation, verdict: Verdict, reason: str | None) -> None:
    judgement = judge(POLICY, FORECAST, production)
    assert judgement.verdict is verdict
    reasons = [text.replace("\u00a0", " ") for text in judgement.reasons]
    assert reason is None or reasons == [reason]


def after_an_outage(late: Tally, new: Tally, first_submitted: datetime) -> Observation:
    """Five minutes after a rollout at noon, with documents that had been waiting."""
    hours = (Hour(start=NOON - HOUR, loosened=late), Hour(start=NOON, loosened=new))
    return Observation(
        since=NOON,
        now=NOON + timedelta(minutes=5),
        comparison=Comparison(documents=Tally(count=200), hours=hours),
        first_submitted=first_submitted,
        oldest_waiting=None,
    )


@pytest.mark.parametrize(
    ("late", "new", "waited", "reason"),
    [
        (27, 27, timedelta(minutes=60), None),
        (
            28,
            0,
            timedelta(minutes=60),
            "з поданого до викочування пропущено м'якше, ніж раніше: 28",
        ),
        (0, 28, timedelta(minutes=60), "пропущено м'якше, ніж раніше: 28 документів"),
        # an hour more, so the worst two hours count: 20 documents, which makes 35
        (35, 0, timedelta(minutes=61), None),
        (36, 0, timedelta(minutes=120), "до викочування пропущено м'якше, ніж раніше: 36"),
        # one that waited for ten days changes nothing for those that came since
        (1, 28, timedelta(days=10), "прогноз допускав 27"),
    ],
)
def test_documents_that_were_waiting_have_a_budget_of_their_own(
    late: int, new: int, waited: timedelta, reason: str | None
) -> None:
    production = after_an_outage(Tally(count=late), Tally(count=new), NOON - waited)
    found = judge(POLICY, FORECAST, production)
    if reason is None:
        assert found.verdict is Verdict.WAIT
    else:
        (text,) = found.reasons
        assert reason in text.replace("\u00a0", " ")


def test_a_rollout_in_the_middle_of_an_hour_shares_it_with_what_came_before() -> None:
    """Submitted in the same hour of the clock, one minute before the rollout."""
    production = replace(
        after_an_outage(Tally(), Tally(count=27), NOON + timedelta(minutes=2)),
        since=NOON + timedelta(minutes=3),
    )
    assert judge(POLICY, FORECAST, production).verdict is Verdict.WAIT


def test_no_forecast_allows_only_the_slack() -> None:
    assert judge(POLICY, Comparison(), observed(loosened=Tally(count=5))).verdict is Verdict.WAIT
    assert (
        judge(POLICY, Comparison(), observed(loosened=Tally(count=6))).verdict is Verdict.ROLL_BACK
    )
