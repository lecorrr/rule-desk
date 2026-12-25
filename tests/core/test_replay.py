from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from datetime import datetime, timedelta

from hypothesis import given
from hypothesis import strategies as st
from samples import NOON, RULE_SETS, case, case_lists, iban, rule, rule_set

from ruledesk.core.deciding import Case, Decider, Posted
from ruledesk.core.model import Action, Decision, RuleSet
from ruledesk.core.replay import (
    EXAMPLES,
    Comparison,
    PastDecision,
    Tally,
    combined,
    compare,
    masked,
    worst_stretch,
)

HOUR = timedelta(hours=1)
CLIENTS = ("11111111", "11111112")
SMALL_ONLY = Decider(rule_set(rule("small", amount={"at_most": "1 000.00"})))
LARGER = Decider(rule_set(rule("small", amount={"at_most": "5 000.00"})))
DAILY = Decider(rule_set(rule("daily", today={"total_at_most": "1 000.00"})))


def decided(decider: Decider, cases: Iterable[Case], switch: int = 1) -> list[PastDecision]:
    """What an engine makes of the cases, client by client."""
    posted: dict[tuple[str, object], Posted] = {}
    history = []
    for one in sorted(cases, key=lambda c: c.document.client_code):
        key = (one.document.client_code, one.day)
        decision = decider.decide(one, posted.get(key, Posted()))
        if decision.action is Action.POST:
            posted[key] = posted.get(key, Posted()).plus(one.document.amount)
        history.append(PastDecision(one, decision, switch))
    return history


@given(RULE_SETS, RULE_SETS, case_lists())
def test_a_replay_comes_to_the_same_decisions(
    then: RuleSet, now: RuleSet, cases: list[Case]
) -> None:
    decider = Decider(then)
    history = decided(decider, cases)
    result = compare(history, {1: decider}, decider, Decider(now))
    assert result.unproven == 0
    assert result.documents.count == len(cases)
    assert result.posted_before.count == sum(p.decision.action is Action.POST for p in history)
    expected = decided(Decider(now), cases)
    changed = [
        (a, b)
        for a, b in zip(history, expected, strict=True)
        if a.decision.action is not b.decision.action
    ]
    assert result.changed == Tally(
        count=len(changed), amount=sum(a.case.document.amount for a, _ in changed)
    )
    assert result.posted_after.count == sum(p.decision.action is Action.POST for p in expected)


@given(RULE_SETS, RULE_SETS, case_lists())
def test_parts_with_other_clients_add_up(then: RuleSet, now: RuleSet, cases: list[Case]) -> None:
    """Also what cannot be repeated, here because the wrong rules are said to have been there."""
    old, new = Decider(then), Decider(now)

    def part(clients: Sequence[str]) -> Comparison:
        own = [c for c in cases if c.document.client_code in clients]
        return compare(decided(old, own), {1: new}, old, new)

    whole = part(["11111111", "11111112", "11111113"])
    assert combined([part(["11111112"]), part(["11111111", "11111113"])]) == whole


def test_parts_meet_in_the_same_hour() -> None:
    cases = [case(id=i, amount=200_000, client_code=code) for i, code in enumerate(CLIENTS)]
    both = {NOON: Tally(count=2, amount=400_000)}
    for old, new, expected in ((SMALL_ONLY, LARGER, (both, {})), (LARGER, SMALL_ONLY, ({}, both))):
        parts = [compare(decided(old, [one]), {1: old}, old, new) for one in cases]
        result = combined(parts)
        assert (_not_empty(result.loosened), _not_empty(result.tightened)) == expected


def _not_empty(by_hour: Mapping[datetime, Tally]) -> dict[datetime, Tally]:
    return {hour: tally for hour, tally in by_hour.items() if tally.count}


def test_no_parts_combine_to_an_empty_comparison() -> None:
    assert combined([]) == Comparison()


def test_a_decision_that_the_rules_do_not_give_is_noticed() -> None:
    history = decided(SMALL_ONLY, [case(id=i, amount=50_000) for i in range(4)])
    for wrong in (1, 2):
        history[wrong] = replace(history[wrong], decision=Decision(Action.REVIEW, "small"))
    result = compare(history, {1: SMALL_ONLY}, SMALL_ONLY, SMALL_ONLY)
    assert result.unproven == 2
    assert [e.document_id for e in result.unproven_examples] == [1, 2]
    assert result.unproven_examples[0].after == Decision(Action.POST, "small")


def test_a_forecast_says_what_changes_for_which_documents() -> None:
    late = HOUR - timedelta.resolution  # the last moment of an hour still belongs to it
    cases = [
        case(id=i, amount=100_000 * i, submitted_at=NOON + i * HOUR + late) for i in range(1, 7)
    ]
    result = compare(decided(SMALL_ONLY, cases), {1: SMALL_ONLY}, SMALL_ONLY, LARGER)
    (shift,) = result.shifts
    assert (shift.before.rule_id, shift.after.rule_id) == ("default", "small")
    assert shift.tally == Tally(count=4, amount=1_400_000) == result.newly_posted
    assert result.posted_before == Tally(count=1, amount=100_000)
    assert result.posted_after == Tally(count=5, amount=1_500_000)
    assert result.loosened == {
        NOON + i * HOUR: Tally(count=1, amount=100_000 * i) for i in range(2, 6)
    }
    assert [(e.document_id, e.payee) for e in result.examples] == [
        (i, masked(iban(1))) for i in (5, 4, 3, 2)
    ]

    back = compare(decided(LARGER, cases), {1: LARGER}, LARGER, SMALL_ONLY)
    assert back.tightened == result.loosened
    assert back.newly_posted == Tally()


def test_the_largest_shift_comes_first() -> None:
    after = Decider(
        rule_set(rule("api", "reject", channel=["api"]), rule("small", amount={"at_most": "5.00"}))
    )
    cases = [case(id=i, amount=50_000, channel="api" if i == 0 else "web") for i in range(3)]
    result = compare(decided(SMALL_ONLY, cases), {1: SMALL_ONLY}, SMALL_ONLY, after)
    assert [(s.after.rule_id, s.tally.count) for s in result.shifts] == [("default", 2), ("api", 1)]


def test_each_rule_set_fills_the_day_its_own_way() -> None:
    """Three payments of 600: with the daily limit one of them passes, without it all of them."""
    cases = [case(id=i, amount=60_000) for i in range(3)]
    for old, new, posted in ((DAILY, SMALL_ONLY, (1, 3)), (SMALL_ONLY, DAILY, (3, 1))):
        result = compare(decided(old, cases), {1: old}, old, new)
        assert result.unproven == 0
        assert (result.posted_before.count, result.posted_after.count) == posted


def test_every_client_has_a_day_of_their_own() -> None:
    cases = [case(id=i, amount=60_000, client_code=code) for i, code in enumerate(CLIENTS)]
    result = compare(decided(DAILY, cases), {1: DAILY}, DAILY, DAILY)
    assert (result.unproven, result.posted_after.count) == (0, 2)


def test_a_new_day_starts_from_nothing() -> None:
    late = datetime.fromisoformat("2026-10-14T20:59:00+00:00")
    cases = [
        case(id=1, amount=60_000, submitted_at=late),
        case(id=2, amount=60_000, submitted_at=late + timedelta(minutes=1)),  # midnight in Kyiv
    ]
    assert [p.decision.action for p in decided(DAILY, cases)] == [Action.POST, Action.POST]
    assert compare(decided(DAILY, cases), {1: DAILY}, DAILY, DAILY).unproven == 0


def test_rules_that_changed_in_the_middle_of_a_day() -> None:
    """The day's totals go on over the switch, and only documents after it are counted."""
    before = [PastDecision(case(id=1, amount=60_000), Decision(Action.POST, "daily"), 1)]
    after = [
        PastDecision(case(id=2, amount=50_000), Decision(Action.POST, "small"), 2),
        PastDecision(case(id=3, amount=500_000), Decision(Action.REVIEW, "default"), 2),
    ]
    rules_then = {1: DAILY, 2: SMALL_ONLY}
    result = compare([*before, *after], rules_then, DAILY, only_switch=2)
    assert result.unproven == 0
    assert result.documents.count == 2
    # with the old rules the day would have been full: 600 posted, and 500 more is above 1000
    assert [(s.before.rule_id, s.after.rule_id, s.tally.count) for s in result.shifts] == [
        ("default", "small", 1)
    ]


def test_an_account_can_be_recognised_and_not_used() -> None:
    assert masked("UA213223130000026007233566001") == "UA…6001"


def test_only_the_largest_examples_are_kept() -> None:
    cases = [case(id=i, amount=100_001 + i) for i in range(2_000)]
    result = compare(decided(SMALL_ONLY, cases), {1: SMALL_ONLY}, SMALL_ONLY, LARGER)
    assert [e.document_id for e in result.examples] == list(range(1_999, 1_999 - EXAMPLES, -1))


def test_a_comparison_survives_storage() -> None:
    cases = [case(id=i, amount=100_000 * i) for i in range(1, 7)]
    result = compare(decided(SMALL_ONLY, cases), {1: SMALL_ONLY}, SMALL_ONLY, LARGER)
    assert Comparison.model_validate_json(result.model_dump_json()) == result


@given(
    st.dictionaries(
        st.integers(0, 40), st.builds(Tally, count=st.integers(0, 9), amount=st.integers(0, 99))
    ),
    st.integers(1, 50),
)
def test_no_stretch_is_worse_than_the_worst_one(tallies: dict[int, Tally], hours: int) -> None:
    by_hour = {NOON + at * HOUR: tally for at, tally in tallies.items()}
    stretches = [
        [tallies.get(at, Tally()) for at in range(start, start + hours)] for start in range(-50, 41)
    ]
    assert worst_stretch(by_hour, hours) == Tally(
        count=max(sum(t.count for t in stretch) for stretch in stretches),
        amount=max(sum(t.amount for t in stretch) for stretch in stretches),
    )
