"""The next step of a release, and what the record makes of switches that people did."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from flows import CHECK, SUBJECT, change
from samples import NOON, POLICY

from ruledesk.core.change import (
    Change,
    Check,
    Release,
    Rollout,
    Stage,
)
from ruledesk.core.flow import (
    InForce,
    MoveTo,
    RollBack,
    RollOutToProduction,
    RollOutToTest,
    Step,
    expected_base,
)
from ruledesk.core.policy import Freeze
from ruledesk.core.releasing import (
    CannotAbortError,
    Trial,
    aborted_by_hand,
    aborted_too_late,
    ahead_of,
    back_in_force,
    displaced,
    first_to_production,
    has_drifted,
    in_production,
    on_test,
    rolled_back,
    to_production,
    without_policy,
)
from ruledesk.core.watching import Judgement, Verdict

URGENT = CHECK.updated(subject=SUBJECT.updated(is_emergency=True))


def coming(stage: Stage, number: int, check: Check = CHECK) -> Change:
    release = Release(number=number, commit="c", digest=f"rules {number}", base="old")
    return change(stage, number, release=release, check=check)


@pytest.mark.parametrize(
    ("changes", "base", "base_of_an_emergency"),
    [
        ([], "now", "now"),
        ([coming(Stage.SCHEDULED, 9), coming(Stage.WATCH, 8)], "rules 9", "rules 8"),
        ([coming(Stage.SCHEDULED, 9), coming(Stage.TEST, 8)], "rules 9", "now"),
        ([coming(Stage.SCHEDULED, 7), coming(Stage.TEST, 8, URGENT)], "rules 8", "rules 8"),
        ([coming(Stage.ROLLED_BACK, 9), coming(Stage.DONE, 8, URGENT)], "now", "now"),
        ([coming(Stage.ABORTED, 7), change(Stage.APPROVED, 6)], "now", "now"),
    ],
)
def test_the_base_of_a_check_is_what_will_be_in_force(
    changes: list[Change], base: str, base_of_an_emergency: str
) -> None:
    assert expected_base(changes, "now", for_emergency=False) == base
    assert expected_base(changes, "now", for_emergency=True) == base_of_an_emergency


HERE = change(Stage.SCHEDULED, 7)
URGENT_HERE = change(Stage.SCHEDULED, 7, check=URGENT)


@pytest.mark.parametrize(
    ("here", "others", "first"),
    [
        (HERE, [], None),
        (HERE, [change(Stage.TEST, 8), change(Stage.CHECKING, 1)], None),
        (HERE, [change(Stage.SCHEDULED, 6), change(Stage.WATCH, 5)], 5),
        (HERE, [change(Stage.TEST, 9, check=URGENT), change(Stage.WATCH, 6)], 9),
        (URGENT_HERE, [change(Stage.SCHEDULED, 6), change(Stage.TEST, 5)], None),
        (URGENT_HERE, [change(Stage.SCHEDULED, 5), change(Stage.WATCH, 6)], 6),
        (URGENT_HERE, [change(Stage.TEST, 6, check=URGENT)], 6),
        (URGENT_HERE, [change(Stage.TEST, 8, check=URGENT)], None),
    ],
)
def test_an_emergency_goes_first(here: Change, others: list[Change], first: int | None) -> None:
    found = first_to_production(here, [*others, here])
    assert (found.pull_request if found else None) == first


def test_only_earlier_releases_are_ahead() -> None:
    here = change(Stage.SCHEDULED, 7)
    others = [change(Stage.SCHEDULED, 6), change(Stage.WATCH, 5), change(Stage.TEST, 8), here]
    assert [c.pull_request for c in ahead_of(here, others)] == [5, 6]
    ended = change(Stage.DONE, 4, release=change(Stage.TEST, 4).release)
    assert ahead_of(here, [change(Stage.CHECKING, 1), ended]) == []


def test_test_has_room_for_one_release() -> None:
    here = change(Stage.TEST)
    assert on_test(here, [], None) == RollOutToTest()
    assert on_test(here, [change(Stage.WATCH, 6)], None) == RollOutToTest()
    assert on_test(here, [change(Stage.TEST, 6)], None) == MoveTo(
        Stage.TEST, ("тестового середовища, там зараз RULE-6",)
    )


@pytest.mark.parametrize(
    ("trial", "stage", "waiting_for"),
    [
        (Trial(0, unproven=0), Stage.TEST, "100 документів без розбіжностей із правилами"),
        (Trial(99, unproven=0), Stage.TEST, "100 документів без розбіжностей із правилами"),
        (Trial(100, unproven=0), Stage.SCHEDULED, "вікна для змін у проді"),
        (Trial(9, unproven=1), Stage.ABORTED, "рушій на тесті вирішив не за правилами: 1 документ"),
    ],
)
def test_a_trial_needs_enough_documents_and_no_surprise(
    trial: Trial, stage: Stage, waiting_for: str
) -> None:
    assert on_test(change(Stage.TEST), [], trial) == MoveTo(stage, (waiting_for,))


THURSDAY = datetime(2026, 12, 24, 10, 0, tzinfo=UTC)
IN_FORCE = InForce(3, "old", "older", release=6, rolled_back=None, reason="RULE-6", since=NOON)


def produce(
    first: Change | None = None,
    in_force: InForce = IN_FORCE,
    now: datetime = THURSDAY,
    **fields: Any,
) -> Step:
    return to_production(change(Stage.SCHEDULED, **fields), first, in_force, POLICY, now)


def test_production_changes_inside_a_window() -> None:
    assert produce() == RollOutToProduction()
    assert produce(now=THURSDAY + timedelta(hours=5)) == MoveTo(
        Stage.SCHEDULED, ("вікна для змін у проді, 25.12.2026 10:00",)
    )


def test_a_window_that_never_comes_is_reported() -> None:
    pause = Freeze(first=date(2026, 1, 1), last=date(2028, 12, 31), title="Пауза")
    policy = POLICY.model_copy(update={"freezes": (pause,)})
    found = to_production(change(Stage.SCHEDULED), None, IN_FORCE, policy, THURSDAY)
    assert found == MoveTo(
        Stage.SCHEDULED, ("вікна для змін, якого немає в політиці на рік уперед",)
    )


def test_one_release_at_a_time() -> None:
    assert produce(change(Stage.WATCH, 6)) == MoveTo(
        Stage.SCHEDULED, ("кінця попередньої зміни, RULE-6",)
    )
    urgent = change(Stage.TEST, 8, check=URGENT)
    assert produce(urgent) == MoveTo(
        Stage.SCHEDULED, ("кінця термінової зміни, RULE-8, вона йде першою",)
    )
    assert produce(urgent, check=URGENT) == MoveTo(
        Stage.SCHEDULED, ("кінця попередньої зміни, RULE-8",)
    )


def test_an_emergency_does_not_wait_for_a_window() -> None:
    night = THURSDAY + timedelta(hours=12)
    assert produce(now=night, check=URGENT) == RollOutToProduction()
    waits = produce(change(Stage.WATCH, 6), now=night, check=URGENT)
    assert isinstance(waits, MoveTo)


def test_production_waits_for_a_policy_that_can_be_read() -> None:
    here = change(Stage.SCHEDULED)
    assert not here.is_emergency
    assert without_policy(here) == MoveTo(
        Stage.SCHEDULED, ("policy.yaml без помилок в основній гілці",)
    )


def test_production_that_moved_meanwhile() -> None:
    same = replace(IN_FORCE, digest="new", release=None)
    assert produce(in_force=same) == MoveTo(Stage.DONE, ("саме ці правила в проді вже діють",))
    others = "у проді діють не ті правила, з якими порівнювали, потрібен новий пул-реквест"
    assert produce(in_force=replace(IN_FORCE, digest="another")) == MoveTo(Stage.ABORTED, (others,))


def test_a_release_that_was_overtaken_is_the_end() -> None:
    urgent = replace(IN_FORCE, digest="urgent", release=8, reason="RULE-8 Стоп")
    assert produce(in_force=urgent) == MoveTo(
        Stage.ABORTED, ("її випередила термінова зміна: RULE-8 Стоп", "потрібен новий пул-реквест")
    )


def test_a_switch_that_was_not_written_down_is_found_again() -> None:
    """The desk was killed right after it. By now the window has closed, and the watch is needed."""
    done = replace(IN_FORCE, digest="new", release=7)
    assert produce(in_force=done, now=THURSDAY + timedelta(hours=12)) == RollOutToProduction()


@pytest.mark.parametrize(
    ("verdict", "expected"),
    [
        (Verdict.KEEP, MoveTo(Stage.DONE, ("усе пішло за прогнозом",))),
        (Verdict.ROLL_BACK, RollBack(("чому",))),
        (Verdict.WAIT, MoveTo(Stage.WATCH, ("120 хв і 1\u00a0000 документів без несподіванок",))),
    ],
)
def test_the_end_of_a_watch(verdict: Verdict, expected: Step) -> None:
    assert in_production(change(Stage.WATCH), Judgement(verdict, ("чому",))) == expected


def test_rules_that_somebody_switched_past_the_desk_end_the_change() -> None:
    ours = Rollout(switch=3, previous="older", since=NOON)
    assert displaced(ours, IN_FORCE, "у проді") is None
    found = displaced(ours, replace(IN_FORCE, switch=4, reason="вручну"), "у проді")
    assert found == MoveTo(Stage.ABORTED, ("у проді діють уже інші правила: вручну",))


@pytest.mark.parametrize("stage", [Stage.SCHEDULED, Stage.WATCH, Stage.DONE])
def test_the_record_follows_a_release_that_was_rolled_back(stage: Stage) -> None:
    """A person may have done it without the desk, or the desk was killed right after it."""
    release = Release(number=7, commit="merge", digest="new", base="old")
    here, other = change(stage, release=release), change(Stage.DONE, 6)
    back = replace(IN_FORCE, switch=4, release=None, rolled_back=7, reason="клієнти скаржаться")
    assert rolled_back([other, here], back) == (
        here,
        MoveTo(Stage.ROLLED_BACK, ("клієнти скаржаться",)),
    )
    assert rolled_back([other, change(Stage.ROLLED_BACK, release=release)], back) is None
    assert rolled_back([other, here], IN_FORCE) is None


# --- past the desk


def out(number: int) -> tuple[str, int, int]:
    """A rollout of rules that have the number of their release in their name."""
    return f"rules {number}", number, 0


def back(number: int, digest: str) -> tuple[str, int, int]:
    return digest, 0, number


FIRST = "rules 0", 0, 0


def history(*switches: tuple[str, int, int]) -> list[InForce]:
    return [
        replace(
            IN_FORCE, switch=i, digest=digest, release=release or None, rolled_back=back or None
        )
        for i, (digest, release, back) in enumerate(switches, start=1)
    ]


OURS = [
    change(number=n, release=Release(number=n, commit="", digest=f"rules {n}", base=""))
    for n in (8, 7, 6)
]


@pytest.mark.parametrize(
    "switches",
    [
        [FIRST],
        [FIRST, out(6)],
        [FIRST, out(6), out(8)],  # release 7 was aborted before it got there
        [FIRST, out(6), back(6, "rules 0")],
        [FIRST, out(6), out(7), back(7, "rules 6")],
        [FIRST, out(6), back(6, "rules 0"), out(7), back(7, "rules 0")],
        # somebody else's rules were there and are gone again
        [FIRST, ("others", 99, 0), back(99, "rules 0")],
        [FIRST, out(6), ("others", 99, 0), back(99, "rules 6")],
        [FIRST, out(6), ("others", 99, 0), ("rules 6", 98, 0)],
        # and a release has replaced them
        [FIRST, ("others", 99, 0), out(6)],
    ],
)
def test_rules_that_the_releases_account_for_are_no_surprise(
    switches: list[tuple[str, int, int]],
) -> None:
    assert not has_drifted(history(*switches), OURS)


@pytest.mark.parametrize(
    "switches",
    [
        [FIRST, ("others", 99, 0)],
        [FIRST, out(6), ("others", 99, 0)],
        [FIRST, ("others", 6, 0)],  # under the number of a release of ours
        [FIRST, out(6), back(6, "others")],
        [FIRST, out(6), out(7), back(7, "rules 6"), ("rules 7", 99, 0)],  # was rolled back
        [FIRST, ("others", 99, 0), ("more", 98, 0), back(98, "others")],
        [FIRST, ("others", 99, 0), out(6), back(6, "others")],
        [FIRST, ("rules 9", 9, 0)],  # a release that is not ours
    ],
)
def test_rules_that_somebody_else_has_put_there_are_noticed(
    switches: list[tuple[str, int, int]],
) -> None:
    assert has_drifted(history(*switches), OURS)


# --- aborted by a person


def test_a_change_between_the_merge_and_production_can_be_aborted() -> None:
    for stage in (Stage.TEST, Stage.SCHEDULED):
        assert aborted_by_hand(change(stage), "передумали") == MoveTo(
            Stage.ABORTED, ("зупинено вручну: передумали",)
        )


@pytest.mark.parametrize(
    ("stage", "instead"),
    [
        (Stage.CHECKING, "ще не злито: відхиліть пул-реквест у Bitbucket"),
        (Stage.APPROVED, "ще не злито: відхиліть пул-реквест у Bitbucket"),
        (Stage.WATCH, "правила вже у проді: їх повертає `rule-desk rollback`"),
        (Stage.DONE, "уже закінчилося"),
        (Stage.ABORTED, "уже закінчилося"),
    ],
)
def test_a_refusal_to_abort_says_what_to_do_instead(stage: Stage, instead: str) -> None:
    with pytest.raises(CannotAbortError) as caught:
        aborted_by_hand(change(stage), "передумали")
    assert str(caught.value) == instead


def test_rules_that_went_out_during_an_abort_are_found() -> None:
    release = Release(number=7, commit="merge", digest="new", base="old")
    out = replace(IN_FORCE, digest="new", release=7)
    aborted, other = change(Stage.ABORTED, release=release), change(Stage.ABORTED, 6)
    assert aborted_too_late([other, aborted], out) == aborted
    assert aborted_too_late([other, aborted], IN_FORCE) is None
    assert aborted_too_late([change(Stage.WATCH)], out) is None


FIRST_TIME = Rollout(switch=4, previous="old", since=NOON)
BACK = InForce(6, "new", "foreign", release=None, rolled_back=99, reason="назад", since=THURSDAY)


def given_up(stage: Stage = Stage.ABORTED, number: int = 7, digest: str = "new") -> Change:
    release = Release(number=number, commit="c", digest=digest, base="old", production=FIRST_TIME)
    return change(stage, number, release=release)


def test_rules_that_come_back_are_watched_again() -> None:
    not_out_yet = change(Stage.SCHEDULED, 8)
    assert back_in_force([not_out_yet, given_up(), given_up(number=6)], BACK) == (
        given_up(),
        Rollout(switch=6, previous="old", since=THURSDAY),
    )


@pytest.mark.parametrize(
    ("changes", "in_force"),
    [
        ([], BACK),
        ([given_up(Stage.WATCH)], BACK),
        ([given_up(Stage.DONE)], BACK),
        ([given_up(digest="another")], BACK),
        ([given_up(Stage.DONE, 8), given_up()], BACK),  # there was a later release
        # somebody has put the same rules there, which is no way back
        ([given_up()], replace(BACK, release=99, rolled_back=None)),
    ],
)
def test_other_rules_are_not_watched_again(changes: list[Change], in_force: InForce) -> None:
    assert back_in_force(changes, in_force) is None
