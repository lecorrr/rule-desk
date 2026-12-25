"""Checks and changes for the tests of the flow. Their digests and commits are words."""

from __future__ import annotations

from typing import Any

from samples import NOON, POLICY

from ruledesk.core.change import Change, Check, Release, Stage, Subject

SUBJECT = Subject(issue="RULE-7", commit="head", main="main", base="old", is_emergency=False)
CHECK = Check(subject=SUBJECT, digest="new", policy=POLICY, checked_at=NOON)


def change(stage: Stage = Stage.CHECKING, number: int = 7, **fields: Any) -> Change:
    release = Release(number=number, commit="merge", digest="new", base="old")
    known = {
        "pull_request": number,
        "issue": f"RULE-{number}",
        "title": f"RULE-{number} Підняти ліміт",
        "author": "i.bondar",
        "head": "head",
        "stage": stage,
        "check": CHECK,
        "release": release if stage in (Stage.TEST, Stage.SCHEDULED, Stage.WATCH) else None,
        "opened_at": NOON,
        "updated_at": NOON,
    }
    return Change.model_validate(known | fields)
