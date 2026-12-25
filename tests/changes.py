"""Checks and changes for tests, with everything in them that a real one has."""

from __future__ import annotations

from typing import Any

from samples import NOON, POLICY, case, rule, rule_set, tax_ids

from ruledesk.core.change import Approval, Change, Check, Release, Role, Rollout, Stage, Subject
from ruledesk.core.deciding import Decider, Posted
from ruledesk.core.lint import ceiling
from ruledesk.core.policy import Impact
from ruledesk.core.reading import Problem
from ruledesk.core.replay import PastDecision, compare

OLD = rule_set(rule("small", amount={"at_most": "1 000.00"}))
NEW = rule_set(rule("small", amount={"at_most": "5 000.00"}))
SUBJECT = Subject(issue="RULE-7", commit="head", main="main", base=OLD.digest, is_emergency=False)


def impact() -> Impact:
    before, after = Decider(OLD), Decider(NEW)
    cases = [case(id=number, amount=number * 100_000) for number in range(1, 7)]
    history = [PastDecision(one, before.decide(one, Posted()), 1) for one in cases]
    forecast = compare(history, {1: before}, before, after)
    return Impact(forecast=forecast, before=ceiling(OLD), after=ceiling(NEW))


LONG_LIST = {"stop": tax_ids(*(f"{number:08d}" for number in range(5_000)))}
LONG_RULES = rule_set(rule("stop", "reject", payee={"in_list": "stop"}), lists=LONG_LIST)
"""More than 32,767 bytes. From there on Oracle takes a text in some places and not in others."""

CHECK = Check(
    subject=SUBJECT,
    digest=NEW.digest,
    impact=impact(),
    why_high=("межу перевищено",),
    remarks=(Problem("rules.yaml", 4, "правило зайве"),),
    policy=POLICY,
    checked_at=NOON,
)
FAILED = Check(
    subject=SUBJECT, problems=(Problem("rules.yaml", 3, "не так"),), policy=POLICY, checked_at=NOON
)
ROLLOUT = Rollout(switch=14, previous=OLD.digest, since=NOON)
RELEASE = Release(
    number=12, commit="m", digest=NEW.digest, base=OLD.digest, test=ROLLOUT, production=ROLLOUT
)


def change(stage: Stage, **fields: Any) -> Change:
    known = {
        "pull_request": 7,
        "issue": "RULE-7",
        "title": "RULE-7 Підняти ліміт",
        "author": "i.bondar",
        "head": "head",
        "stage": stage,
        "waiting_for": ("чогось",),
        "check": CHECK,
        "approvals": (Approval(login="o.koval", role=Role.REVIEWER),),
        "release": RELEASE,
        "opened_at": NOON,
        "updated_at": NOON,
    }
    return Change.model_validate(known | fields)


def new(stage: Stage = Stage.CHECKING, **fields: Any) -> Change:
    """A change of which nothing is known yet."""
    return change(stage, **{"check": None, "release": None, "approvals": ()} | fields)
