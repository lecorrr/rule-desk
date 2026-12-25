"""The next step of a release: test, a window in production, the watch, and the way back.

As in `flow`, nothing is done here, and every step can be done again without harm.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

from ruledesk.core.change import (
    BEFORE_MERGE,
    FINISHED,
    UNDER_WAY,
    Change,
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
)
from ruledesk.core.model import KYIV
from ruledesk.core.policy import POLICY_FILE, Policy
from ruledesk.core.text import documents, of_documents
from ruledesk.core.watching import Judgement, Verdict
from ruledesk.errors import RuleDeskError


@dataclass(frozen=True, slots=True)
class Trial:
    """How the release does on test."""

    decided: int
    unproven: int
    """Documents that the engine on test decided otherwise than a replay does."""


def displaced(rollout: Rollout, in_force: InForce, where: str) -> MoveTo | None:
    """The end of a change when somebody switched the rules past the desk. None: they are still in
    force. A rollback is no such case, see `rolled_back`."""
    if in_force.switch == rollout.switch:
        return None
    return MoveTo(Stage.ABORTED, (f"{where} діють уже інші правила: {in_force.reason}",))


def rolled_back(changes: Iterable[Change], in_force: InForce) -> tuple[Change, MoveTo] | None:
    """The change whose release was rolled back, if its record does not say so yet.

    The database of the bank is where rules are rolled back: by the desk, or by a person with a
    command that works without the desk. The record follows.
    """
    for change in changes:
        release = change.release
        if release is None or release.number != in_force.rolled_back:
            continue
        if change.stage is not Stage.ROLLED_BACK:
            return change, MoveTo(Stage.ROLLED_BACK, (in_force.reason,))
    return None


class CannotAbortError(RuleDeskError):
    """Says to the person who tried what they can do instead."""


def aborted_by_hand(change: Change, why: str) -> MoveTo:
    """The end that a person gives to a change that is merged and not yet in production."""
    if change.stage in BEFORE_MERGE:
        raise CannotAbortError("ще не злито: відхиліть пул-реквест у Bitbucket")
    if change.stage is Stage.WATCH:
        raise CannotAbortError("правила вже у проді: їх повертає `rule-desk rollback`")
    if change.stage in FINISHED:
        raise CannotAbortError("уже закінчилося")
    return MoveTo(Stage.ABORTED, (f"зупинено вручну: {why}",))


def aborted_too_late(changes: Iterable[Change], in_force: InForce) -> Change | None:
    """The change that a person aborted in the very moment in which its rules went out. Nobody would
    watch them any more, and nobody wants them there."""
    for change in changes:
        release = change.release
        if release is not None and release.number == in_force.release:
            return change if change.stage is Stage.ABORTED else None
    return None


def back_in_force(changes: Iterable[Change], in_force: InForce) -> tuple[Change, Rollout] | None:
    """The release whose rules came back, because somebody rolled back what had displaced them.

    It was given up when they were displaced, before its watch was over. Without another one, rules
    that nobody has judged would stay. `changes` have the latest release first.
    """
    for change in changes:
        release = change.release
        if release is None or release.production is None:
            continue
        is_back = in_force.rolled_back is not None and in_force.digest == release.digest
        if change.stage is not Stage.ABORTED or not is_back:
            return None
        previous = release.production.previous
        return change, Rollout(switch=in_force.switch, previous=previous, since=in_force.since)
    return None


def has_drifted(switches: Iterable[InForce], changes: Iterable[Change]) -> bool:
    """Whether production has other rules now than the first ones and the releases account for.
    Whoever has the password of the desk can put some there, without a check and an approval.

    `switches` are all there were, the first one first.
    """
    ours = {change.release.number: change.release.digest for change in changes if change.release}
    in_force = expected = None
    replaced: dict[int, str | None] = {}
    for switch in switches:
        in_force = switch.digest
        if switch.release is not None:
            if ours.get(switch.release) == in_force:
                replaced[switch.release] = expected
                expected = in_force
        elif switch.rolled_back is None:
            expected = in_force  # the first rules
        else:
            expected = replaced.get(switch.rolled_back, expected)
    return in_force != expected


def ahead_of(change: Change, changes: Iterable[Change]) -> list[Change]:
    """The releases before this one that have not come to their end, the oldest first."""
    earlier = [
        (other.release.number, other)
        for other in changes
        if other.stage in UNDER_WAY and other.release is not None
    ]
    own = _release(change).number
    return [other for number, other in sorted(earlier, key=lambda pair: pair[0]) if number < own]


def first_to_production(change: Change, changes: Iterable[Change]) -> Change | None:
    """The release that this one waits for in production, if there is one."""
    first = [
        other for other in changes if other.stage in UNDER_WAY and _goes_first(other, before=change)
    ]
    return min(
        first, key=lambda other: (not other.is_emergency, _release(other).number), default=None
    )


def _goes_first(other: Change, *, before: Change) -> bool:
    """In their order. But an emergency overtakes those that have not gone out yet: whatever holds
    them, a freeze or a window, must not hold an emergency."""
    if other.is_emergency is not before.is_emergency:
        return other.is_emergency or other.stage is Stage.WATCH
    return _release(other).number < _release(before).number


def on_test(change: Change, ahead: Iterable[Change], trial: Trial | None) -> Step:
    """`trial` is None until the release is in force on test."""
    before = next((other for other in ahead if other.stage is Stage.TEST), None)
    if trial is None:
        if before is not None:
            return MoveTo(Stage.TEST, (f"тестового середовища, там зараз {before.issue}",))
        return RollOutToTest()
    if trial.unproven:
        why = f"рушій на тесті вирішив не за правилами: {documents(trial.unproven)}"
        return MoveTo(Stage.ABORTED, (why,))
    if trial.decided < _policy(change).test.documents:
        return on_trial(change)
    return MoveTo(Stage.SCHEDULED, ("вікна для змін у проді",))


def on_trial(change: Change) -> MoveTo:
    wanted = _policy(change).test.documents
    return MoveTo(Stage.TEST, (f"{of_documents(wanted)} без розбіжностей із правилами",))


def to_production(
    change: Change, first: Change | None, in_force: InForce, policy: Policy, now: datetime
) -> Step:
    """`policy` is the one on the main branch now: a freeze can be announced after the merge."""
    if first is not None:
        return _behind(first, change)
    release = _release(change)
    if in_force.release == release.number:
        return RollOutToProduction()  # it was done, only not written down
    if in_force.digest == release.digest:
        return MoveTo(Stage.DONE, ("саме ці правила в проді вже діють",))
    if in_force.release is not None and in_force.release > release.number:
        why = f"її випередила термінова зміна: {in_force.reason}"
        return MoveTo(Stage.ABORTED, (why, "потрібен новий пул-реквест"))
    if in_force.digest != release.base:
        why = "у проді діють не ті правила, з якими порівнювали, потрібен новий пул-реквест"
        return MoveTo(Stage.ABORTED, (why,))
    return _wait_for_window(change, policy, now)


def _behind(first: Change, change: Change) -> MoveTo:
    if first.is_emergency and not change.is_emergency:
        why = f"кінця термінової зміни, {first.issue}, вона йде першою"
    else:
        why = f"кінця попередньої зміни, {first.issue}"
    return MoveTo(Stage.SCHEDULED, (why,))


def without_policy(change: Change) -> MoveTo:
    """The policy on the main branch cannot be read, so nobody knows whether there is a freeze."""
    return MoveTo(change.stage, (f"{POLICY_FILE} без помилок в основній гілці",))


def _wait_for_window(change: Change, policy: Policy, now: datetime) -> Step:
    if change.is_emergency:
        return RollOutToProduction()
    opening = policy.next_opening(now)
    if opening == now:
        return RollOutToProduction()
    if opening is None:
        return MoveTo(Stage.SCHEDULED, ("вікна для змін, якого немає в політиці на рік уперед",))
    at = f"{opening.astimezone(KYIV):%d.%m.%Y %H:%M}"
    return MoveTo(Stage.SCHEDULED, (f"вікна для змін у проді, {at}",))


def in_production(change: Change, judgement: Judgement) -> Step:
    if judgement.verdict is Verdict.ROLL_BACK:
        return RollBack(judgement.reasons)
    if judgement.verdict is Verdict.KEEP:
        return MoveTo(Stage.DONE, ("усе пішло за прогнозом",))
    return under_watch(change)


def under_watch(change: Change) -> MoveTo:
    watch = _policy(change).watch
    still = f"{watch.minutes} хв і {of_documents(watch.documents)} без несподіванок"
    return MoveTo(Stage.WATCH, (still,))


def _release(change: Change) -> Release:
    if change.release is None:
        raise ValueError(f"pull request {change.pull_request} has no release")
    return change.release


def _policy(change: Change) -> Policy:
    if change.check is None or change.check.policy is None:
        raise ValueError(f"pull request {change.pull_request} was never checked")
    return change.check.policy
