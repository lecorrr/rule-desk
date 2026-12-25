"""The check of a pull request: its files, and what they would have done to the past month."""

from __future__ import annotations

from datetime import date, datetime, timedelta

from ruledesk.core import messages
from ruledesk.core.change import NOT_ENDED, Change, Check, Subject
from ruledesk.core.flow import holder_of, issue_key
from ruledesk.core.inspecting import Inspection, inspect
from ruledesk.core.lint import RaisedDay, ceiling, raised_day
from ruledesk.core.model import KYIV, RuleSet
from ruledesk.core.policy import POLICY_CHANGES, Impact, Policy
from ruledesk.core.reading import Problem
from ruledesk.ports import CodeHost, Environment, Registry, Replay


class Checker:
    def __init__(self, code: CodeHost, registry: Registry, production: Environment) -> None:
        self._code = code
        self._registry = registry
        self._production = production

    def check(self, change: Change, subject: Subject) -> Check:
        now = self._production.now()
        found = inspect(self._code.files(subject.commit), self._code.files(subject.main))
        problems = [*self._about_the_pull_request(change, subject), *found.problems]
        impact = None
        if not problems and found.rules is not None and found.policy is not None:
            before = self._rules(subject.base)
            if before.digest != found.rules.digest:
                first, last = _whole_days(now, found.policy)
                forecast = self._production.replay(Replay(first, last, before, found.rules))
                if forecast.unproven:
                    problems.append(Problem("", 0, messages.unproven(forecast)))
                else:
                    impact = Impact(
                        forecast=forecast,
                        before=ceiling(before),
                        after=ceiling(found.rules),
                        policy_changes=found.policy_changes,
                        is_emergency=subject.is_emergency,
                        raised_day=_raised_day(before, found.rules, found.policy),
                        days=self._days_of_a_young_bank(first, last),
                    )
        return Check(
            subject=subject,
            digest=found.rules.digest if found.rules else None,
            problems=tuple(problems),
            remarks=_remarks(found, subject.base),
            impact=impact,
            why_high=_why_high(found, impact),
            policy=found.policy,
            checked_at=now,
        )

    def _about_the_pull_request(self, change: Change, subject: Subject) -> list[Problem]:
        texts = []
        if subject.issue is None:
            texts.append(self._why_no_issue(change))
        if not self._code.contains(subject.commit, subject.main):
            texts.append("гілка відстала: влийте в неї основну, інакше прогноз буде не про те")
        return [Problem("", 0, text) for text in texts]

    def _why_no_issue(self, change: Change) -> str:
        key = issue_key(change.title)
        if key is None:
            return "назва пул-реквеста має починатися з номера задачі: «RULE-12 Підняти ліміт»"
        holder = holder_of(key, self._registry.changes(NOT_ENDED), change)
        if holder is not None:
            return f"задачу {key} вже веде пул-реквест {holder}, для цього потрібна своя"
        return f"задачі {key} немає в Jira"

    def _days_of_a_young_bank(self, first: date, last: date) -> int | None:
        """None: there is as much history as the policy asks for. Days without any would make the
        average day look smaller than it is."""
        begun = self._production.first_day()
        if begun is None or begun <= first:
            return None
        return max(1, (last - begun).days + 1)

    def _rules(self, digest: str) -> RuleSet:
        """The registry knows every release, and the bank the rules it had before the desk."""
        return self._registry.rules(digest) or self._production.rules(digest)


def _whole_days(now: datetime, policy: Policy) -> tuple[date, date]:
    """Today is not over, so the last whole day is yesterday."""
    yesterday = now.astimezone(KYIV).date() - timedelta(days=1)
    return yesterday - timedelta(days=policy.replay.days - 1), yesterday


def _raised_day(before: RuleSet, after: RuleSet, policy: Policy) -> RaisedDay | None:
    """Only where the policy asks for it, so that other records stay as the version before wrote
    them."""
    asked = policy.high_impact.client_day_without_person is not None
    return raised_day(before, after) if asked else None


def _remarks(found: Inspection, base: str) -> tuple[Problem, ...]:
    """Rules that were rolled back or aborted are still on the main branch. A change that is built
    on them brings them along, and its diff does not show it."""
    if found.rules is None or found.on_main is None:
        return found.remarks
    if base in (found.rules.digest, found.on_main.digest):
        return found.remarks
    return (*found.remarks, Problem("", 0, messages.MAIN_DIFFERS))


def _why_high(found: Inspection, impact: Impact | None) -> tuple[str, ...]:
    if impact is not None and found.policy is not None:
        return found.policy.why_high(impact)
    return (POLICY_CHANGES,) if found.policy_changes else ()
