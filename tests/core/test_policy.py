from datetime import UTC, date, datetime, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st
from samples import POLICY, POLICY_TEXT

from ruledesk.core.policy import Policy
from ruledesk.core.reading import UnreadableError, read_model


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
        ("first: 2026-12-28", "first: 2027-12-28", "policy.yaml:12: freezes.1: first має бути"),
        ("changed_percent: 1.5", "changed_percent: nan", "policy.yaml:5: high_impact.changed_perc"),
        ("[n.shevchuk]", "[]", "policy.yaml:2: risk_officers: треба щонайменше 1"),
        ("2026-12-28", "28.12.2026", "policy.yaml:12: freezes.1.first: дату пишіть так"),
        ("minutes: 120", "minutes: 0", "policy.yaml:14: watch.minutes: має бути не менше 1"),
    ],
)
def test_a_mistake_in_the_policy_is_named(old: str, new: str, message: str) -> None:
    with pytest.raises(UnreadableError) as caught:
        read_model(Policy, {"policy.yaml": POLICY_TEXT.replace(old, new)}, "policy.yaml")
    assert message in str(caught.value)
