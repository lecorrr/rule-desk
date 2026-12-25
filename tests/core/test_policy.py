from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st
from samples import POLICY, POLICY_TEXT

from ruledesk.core.lint import Ceiling, RaisedDay
from ruledesk.core.model import Action, Decision
from ruledesk.core.policy import Impact, Policy, percent
from ruledesk.core.reading import UnreadableError, read_model
from ruledesk.core.replay import Comparison, Shift, Tally

HALF_A_MILLION = 50_000_000


def impact(changed: int = 0, amount: int = 0, documents: int = 10_000, **fields: Any) -> Impact:
    shift = Shift(
        before=Decision(Action.REVIEW, "default"),
        after=Decision(Action.POST, "small"),
        tally=Tally(count=changed, amount=amount),
    )
    forecast = Comparison(documents=Tally(count=documents), shifts=(shift,) if changed else ())
    same = Ceiling(100, None)
    return Impact(**{"forecast": forecast, "before": same, "after": same} | fields)


def test_people_are_the_same_however_their_logins_are_typed() -> None:
    assert POLICY.reviewers == {"o.koval", "i.bondar"}


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (impact(), None),
        (impact(changed=150), None),
        (impact(changed=151), "1.51% документів, межа 1.5%"),
        (impact(changed=1, amount=30 * 100_000), None),
        (impact(changed=1, amount=30 * 100_001), "1 000.01 грн на день, межа 1 000.00"),
        (
            impact(documents=999),
            "замало історії для прогнозу: 999 документів із потрібних 1 000",
        ),
        (impact(documents=1_000), None),
        # the same money in three days, because the bank has no more history than that
        (impact(changed=1, amount=30 * 100_000, days=3), "10 000.00 грн на день"),
        (impact(changed=1, amount=3 * 100_000, days=3), None),
        (impact(documents=0), "замало історії"),
        (impact(after=Ceiling(HALF_A_MILLION, None)), None),
        (impact(after=Ceiling(HALF_A_MILLION + 1, None)), "до 500 000.01 грн, межа 500 000.00"),
        (impact(after=Ceiling(None, None)), "будь-яка сума"),
        # above the limit, but lower than it was before
        (impact(before=Ceiling(None, None), after=Ceiling(HALF_A_MILLION + 1, None)), None),
        (
            impact(
                before=Ceiling(HALF_A_MILLION + 2, None), after=Ceiling(HALF_A_MILLION + 1, None)
            ),
            None,
        ),
        (impact(before=Ceiling(None, None), after=Ceiling(None, None)), None),
        (impact(raised_day=RaisedDay("Малі", 1_000_000)), None),
        (impact(raised_day=RaisedDay("Малі", 1_000_001)), "до 10 000.01 грн на день, межа 10 000"),
        (
            impact(raised_day=RaisedDay("Малі", None)),
            "«Малі» один клієнт зможе провести без людини",
        ),
        (impact(policy_changes=True), "policy.yaml"),
        (impact(is_emergency=True), "поза вікном"),
    ],
)
def test_why_a_risk_officer_is_needed(change: Impact, reason: str | None) -> None:
    reasons = POLICY.why_high(change)
    if reason is None:
        assert reasons == ()
    else:
        assert len(reasons) == 1
        assert reason in reasons[0].replace("\u00a0", " ")


def kyiv(text: str) -> datetime:
    return datetime.fromisoformat(text).astimezone(UTC)


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        ("2026-12-24T10:00+02:00", "2026-12-24T10:00+02:00"),
        ("2026-12-24T15:59:59+02:00", "2026-12-24T15:59:59+02:00"),
        ("2026-12-24T09:00+02:00", "2026-12-24T10:00+02:00"),
        ("2026-12-24T16:00+02:00", "2026-12-25T10:00+02:00"),
        ("2026-12-25T12:00+02:00", "2027-01-04T10:00+02:00"),  # a weekend and then the freeze
        ("2027-01-03T23:59+02:00", "2027-01-04T10:00+02:00"),
        ("2026-10-24T12:00+03:00", "2026-10-26T10:00+02:00"),  # the clock goes back in between
    ],
)
def test_when_production_may_change(now: str, expected: str) -> None:
    assert POLICY.next_opening(kyiv(now)) == kyiv(expected)


@given(
    st.integers(0, 2 * 365 * 24 * 60).map(
        lambda minute: datetime(2026, 1, 1, tzinfo=UTC) + timedelta(minutes=minute)
    )
)
def test_no_earlier_minute_would_do(now: datetime) -> None:
    opening = POLICY.next_opening(now)
    assert opening is not None
    assert opening >= now
    assert POLICY.next_opening(opening) == opening
    if opening > now:
        for minutes in (1, 7, 61, 60 * 20):
            earlier = max(now, opening - timedelta(minutes=minutes))
            assert POLICY.next_opening(earlier) == opening


def test_both_ends_of_a_freeze_belong_to_it() -> None:
    frozen = [date(2026, 12, 27) + timedelta(days=n) for n in range(9)]
    assert [POLICY.freeze_on(day) is not None for day in frozen] == [False, *[True] * 7, False]


def test_windows_of_a_day_open_in_their_order() -> None:
    """However they stand in the file."""
    evening_first = """\
windows:
  - {days: [thu], hours: 18:00-19:00}
  - {days: [thu], hours: 08:00-09:00}
"""
    text = POLICY_TEXT[: POLICY_TEXT.index("windows:")] + evening_first
    text += POLICY_TEXT[POLICY_TEXT.index("test:") :]
    policy = read_model(Policy, {"policy.yaml": text}, "policy.yaml")
    morning = policy.next_opening(kyiv("2026-12-24T07:00+02:00"))
    assert morning == kyiv("2026-12-24T08:00+02:00")
    assert policy.next_opening(kyiv("2026-12-24T09:00+02:00")) == kyiv("2026-12-24T18:00+02:00")


def test_a_part_of_nothing_is_nothing() -> None:
    assert (percent(0, 0), percent(1, 8)) == (0, 12.5)


def test_a_freeze_without_an_end_never_opens() -> None:
    frozen = POLICY_TEXT.replace("last: 2027-01-03", "last: 2036-01-03")
    policy = read_model(Policy, {"policy.yaml": frozen}, "policy.yaml")
    assert policy.next_opening(kyiv("2026-12-29T12:00+02:00")) is None
    freeze = policy.freeze_on(date(2030, 1, 1))
    assert freeze is not None
    assert freeze.title == "Закриття року"


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("first: 2026-12-28", "first: 2027-12-28", "policy.yaml:13: freezes.1: first має бути"),
        ("changed_percent: 1.5", "changed_percent: nan", "policy.yaml:5: high_impact.changed_perc"),
        ("[n.shevchuk]", "[]", "policy.yaml:2: risk_officers: треба щонайменше 1"),
        ("2026-12-28", "28.12.2026", "policy.yaml:13: freezes.1.first: дату пишіть так"),
        ("minutes: 120", "minutes: 0", "policy.yaml:15: watch.minutes: має бути не менше 1"),
    ],
)
def test_a_mistake_in_the_policy_is_named(old: str, new: str, message: str) -> None:
    with pytest.raises(UnreadableError) as caught:
        read_model(Policy, {"policy.yaml": POLICY_TEXT.replace(old, new)}, "policy.yaml")
    assert message in str(caught.value)
