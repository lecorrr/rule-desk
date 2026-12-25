"""After the merge: test, a window in production, and the watch that keeps rules or rolls them back.

Nothing here waits for Jira, Confluence or Bitbucket, except that production does not change while
nobody can read whether there is a freeze.
"""

from __future__ import annotations

import logging
from datetime import date, datetime

from ruledesk.core.change import UNDER_WAY, Change, Release, Rollout, Stage
from ruledesk.core.flow import InForce, MoveTo, RollBack, RollOutToProduction, RollOutToTest, Step
from ruledesk.core.model import KYIV, RuleSet
from ruledesk.core.policy import POLICY_FILE, Policy
from ruledesk.core.reading import UnreadableError, read_model
from ruledesk.core.releasing import (
    Trial,
    aborted_too_late,
    ahead_of,
    back_in_force,
    displaced,
    first_to_production,
    has_drifted,
    in_production,
    on_test,
    on_trial,
    rolled_back,
    to_production,
    under_watch,
    without_policy,
)
from ruledesk.core.replay import Comparison
from ruledesk.core.watching import Observation, judge
from ruledesk.desk.loops import Round
from ruledesk.desk.records import Records
from ruledesk.ports import (
    CodeHost,
    Environment,
    Registry,
    Replay,
    RuleStore,
    SwitchRejectedError,
    UnavailableError,
)

log = logging.getLogger(__name__)

_RECENT_RELEASES = 100
_LOOK_SECONDS = 5.0
"""How often a release is looked at while it is on trial or on watch. Money may be leaving."""


class Deployer:
    def __init__(
        self,
        code: CodeHost,
        registry: Registry,
        test: Environment,
        production: Environment,
        records: Records,
    ) -> None:
        self._code = code
        self._registry = registry
        self._test = test
        self._production = production
        self._records = records
        self.round = Round(self._follow)
        self.drift: str | None = None
        """Rules in production that no release has put there, for the health check."""

    def run_once(self) -> float | None:
        self._roll_back_aborted()
        self._record_rollback()
        self._watch_again()
        under_way = self._registry.changes(UNDER_WAY)
        under_way.sort(key=lambda change: change.stage is not Stage.WATCH)  # money first
        self.round.run([change.pull_request for change in under_way])
        self._check_for_drift()
        stages = {change.stage for change in self._registry.changes(UNDER_WAY)}
        return _LOOK_SECONDS if stages & {Stage.TEST, Stage.WATCH} else None

    def _follow(self, number: int) -> None:
        under_way = self._registry.changes(UNDER_WAY)
        change = next((change for change in under_way if change.pull_request == number), None)
        if change is None or change.release is None:
            return
        try:
            match change.stage:
                case Stage.WATCH:
                    self._watch(change, change.release)
                case Stage.TEST:
                    self._test_release(change, change.release, ahead_of(change, under_way))
                case _:
                    first = first_to_production(change, under_way)
                    self._release_to_production(change, change.release, first)
        except SwitchRejectedError as error:
            log.warning("pull request %d: %s", number, error)  # the next run sees why

    # --- test

    def _test_release(self, change: Change, release: Release, ahead: list[Change]) -> None:
        trial = None
        if release.test is not None:
            end = displaced(release.test, _in_force(self._test), "на тесті")
            if end is not None:
                self._records.move(change, end)
                return
            trial = self._trial(release, release.test)
        step = on_test(change, ahead, trial)
        if isinstance(step, RollOutToTest):
            rules, in_force = self._rules(release), _in_force(self._test)
            rollout = self._test.roll_out(release.number, rules, in_force.digest, change.title)
            self._records.move(change, on_trial(change), release=release.updated(test=rollout))
        else:
            self._records.move(change, _as_move(step))

    def _trial(self, release: Release, rollout: Rollout) -> Trial:
        comparison = _since_rollout(self._test, rollout, self._rules(release))
        return Trial(decided=comparison.documents.count, unproven=comparison.unproven)

    # --- production

    def _release_to_production(
        self, change: Change, release: Release, first: Change | None
    ) -> None:
        try:
            policy = self._policy_for(change)
        except UnavailableError as error:
            log.warning("pull request %d waits, nobody can read the policy: %s",
                        change.pull_request, error)  # fmt: skip
            return
        except UnreadableError:
            self._records.move(change, without_policy(change))
            return
        production = self._production
        step = to_production(change, first, _in_force(production), policy, production.now())
        if isinstance(step, RollOutToProduction):
            rules = self._rules(release)
            rollout = production.roll_out(release.number, rules, release.base, change.title)
            release = release.updated(production=rollout)
            self._records.move(change, under_watch(change), release=release)
        else:
            self._records.move(change, _as_move(step))

    def _policy_for(self, change: Change) -> Policy:
        """Freezes and windows as they are on the main branch now. An emergency asks for neither."""
        if change.is_emergency and change.check is not None and change.check.policy is not None:
            return change.check.policy
        return read_model(Policy, self._code.files(self._code.main()), POLICY_FILE)

    def _watch(self, change: Change, release: Release) -> None:
        rollout, check = release.production, change.check
        if rollout is None or check is None or check.impact is None or check.policy is None:
            raise ValueError(f"release {release.number} is watched and never went out")
        end = displaced(rollout, _in_force(self._production), "у проді")
        if end is not None:
            self._records.move(change, end)
            return
        before = self._production.rules(rollout.previous)
        observed = self._observe(rollout, before)
        step = in_production(change, judge(check.policy.watch, check.impact.forecast, observed))
        if isinstance(step, RollBack):
            self._roll_back(release, before, step.reasons)
            self._record_rollback()
        else:
            self._records.move(change, _as_move(step))

    def _observe(self, rollout: Rollout, before: RuleSet) -> Observation:
        production = self._production
        waiting = production.oldest_waiting()
        return Observation(
            since=rollout.since,
            now=production.now(),
            comparison=_since_rollout(production, rollout, before),
            first_submitted=production.span(rollout.switch).first_submitted,
            oldest_waiting=None if waiting is None else max(waiting, rollout.since),
        )

    def _roll_back(self, release: Release, before: RuleSet, reasons: tuple[str, ...]) -> None:
        why = "; ".join(reasons)
        self._production.roll_back(release.number, before, release.digest, why)
        log.warning("release %d was rolled back: %s", release.number, why)

    def _roll_back_aborted(self) -> None:
        releases = self._registry.releases(_RECENT_RELEASES)
        change = aborted_too_late(releases, _in_force(self._production))
        if change is not None and change.release is not None:
            before = self._production.rules(change.release.base)
            self._roll_back(change.release, before, change.waiting_for)

    def _record_rollback(self) -> None:
        """The bank's database is where rules are rolled back, and a person can do it there too."""
        releases = self._registry.releases(_RECENT_RELEASES)
        found = rolled_back(releases, _in_force(self._production))
        if found is not None:
            self._records.move(*found)

    def _watch_again(self) -> None:
        releases = self._registry.releases(_RECENT_RELEASES)
        found = back_in_force(releases, _in_force(self._production))
        if found is not None and found[0].release is not None:
            change, rollout = found
            release = found[0].release.updated(production=rollout)
            self._records.move(change, under_watch(change), release=release)

    def _check_for_drift(self) -> None:
        found = find_drift(self._registry, self._production)
        drift = None
        if found is not None:
            drift = (
                "production has rules that came past the desk: "
                f"switch {found.switch}, «{found.reason}»"
            )
            if drift != self.drift:
                log.error(drift)
        self.drift = drift

    def _rules(self, release: Release) -> RuleSet:
        rules = self._registry.rules(release.digest)
        if rules is None:
            raise LookupError(f"the registry has no rules of release {release.number}")
        return rules


def find_drift(registry: Registry, production: RuleStore) -> InForce | None:
    """The rules in force in production, if no release has put them there."""
    # In this order, because a release is written down before it goes out.
    switches = production.switches()
    releases = registry.releases(_RECENT_RELEASES)
    return switches[-1] if has_drifted(switches, releases) else None


def _in_force(environment: Environment) -> InForce:
    found = environment.in_force()
    if found is None:
        raise LookupError("an environment has no rules in force, see `rule-desk bootstrap`")
    return found


def _since_rollout(environment: Environment, rollout: Rollout, before: RuleSet) -> Comparison:
    """What was decided since the rollout, beside what `before` would have decided."""
    first_day = environment.span(rollout.switch).first_day
    if first_day is None:
        return Comparison()
    today = _kyiv_day(environment.now())
    return environment.replay(Replay(first_day, today, before, only_switch=rollout.switch))


def _kyiv_day(moment: datetime) -> date:
    return moment.astimezone(KYIV).date()


def _as_move(step: Step) -> MoveTo:
    if not isinstance(step, MoveTo):
        raise TypeError(f"no such step here: {step}")
    return step
