"""Everything that the files alone say about a change, without a database and without history."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass

from ruledesk.core.examples import CASES_FILE, failed_cases, read_cases
from ruledesk.core.lint import DeadRule, dead_rules
from ruledesk.core.model import RuleSet
from ruledesk.core.policy import POLICY_FILE, Policy
from ruledesk.core.reading import (
    LISTS_FOLDER,
    RULES_FILE,
    Files,
    Problem,
    UnreadableError,
    lines_of,
    list_name,
    read_model,
    read_rules,
)


def is_ours(path: str) -> bool:
    """Whether a file of the repository says anything about the rules."""
    return path in (RULES_FILE, CASES_FILE, POLICY_FILE) or path.startswith(LISTS_FOLDER)


@dataclass(frozen=True, slots=True)
class Inspection:
    rules: RuleSet | None = None
    """None: they cannot be read."""
    policy: Policy | None = None
    """The policy on the main branch, which this change has to follow."""
    policy_changes: bool = False
    on_main: RuleSet | None = None
    """The rules on the main branch. None: they cannot be read, and this change may repair them."""
    problems: tuple[Problem, ...] = ()
    remarks: tuple[Problem, ...] = ()


def inspect(files: Files, main: Files) -> Inspection:
    """`files` are those of the change, `main` those of the main branch."""
    policy, on_main = _attempt(lambda: read_model(Policy, main, POLICY_FILE))
    own_policy, in_policy = _attempt(lambda: read_model(Policy, files, POLICY_FILE))
    cases, in_cases = _attempt(lambda: read_cases(files))
    rules, in_rules = _attempt(lambda: read_rules(files))
    rules_on_main, _ = _attempt(lambda: read_rules(main))
    problems = [*map(_on_main, on_main), *in_policy, *in_cases, *in_rules]
    if rules is not None:
        problems += _dead(files, rules)
        problems += failed_cases(files, cases, rules) if cases is not None else ()
    return Inspection(
        rules=rules,
        policy=policy,
        policy_changes=own_policy is not None and own_policy != policy,
        on_main=rules_on_main,
        problems=tuple(sorted(problems)),
        remarks=() if rules is None else tuple(_unused_lists(files, rules)),
    )


def _attempt[T](read: Callable[[], T]) -> tuple[T | None, tuple[Problem, ...]]:
    """What `read` gives, or why it gives nothing: one broken file should not hide the next."""
    try:
        return read(), ()
    except UnreadableError as error:
        return None, tuple(error.problems)


def _on_main(problem: Problem) -> Problem:
    return Problem("", 0, f"в основній гілці з помилкою {problem}")


def _dead(files: Files, rules: RuleSet) -> list[Problem]:
    dead = {one.rule_id: one for one in dead_rules(rules)}
    found = [(index, dead[rule.id]) for index, rule in enumerate(rules.rules) if rule.id in dead]
    lines = lines_of(files, RULES_FILE, *(("rules", index) for index, _ in found))
    return [
        Problem(RULES_FILE, line, _why_dead(one))
        for line, (_, one) in zip(lines, found, strict=True)
    ]


def _why_dead(dead: DeadRule) -> str:
    if dead.taken_by is None:
        return f"правило «{dead.rule_id}» суперечить собі й не підійде жодному документу"
    result = ", і рішення буде інше" if dead.changes_action else ""
    return (
        f"правило «{dead.rule_id}» ніколи не спрацює: "
        f"усі його документи раніше забирає «{dead.taken_by}»{result}"
    )


def _unused_lists(files: Files, rules: RuleSet) -> Iterator[Problem]:
    for path in sorted(files):
        name = list_name(path)
        if name is not None and name not in rules.lists:
            yield Problem(path, 0, "жодне правило не згадує цей список")
