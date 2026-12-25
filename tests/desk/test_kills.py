"""The desk is killed after each write that it ever makes, and starts again.

Whatever it had in its own memory is gone. Every scenario still has to end the same way, and nobody
may read anything twice.
"""

from __future__ import annotations

import re
from collections.abc import Callable

import pytest
from faults import Killed
from harness import Harness, new_harness
from samples import repository
from world import AUTHOR

from ruledesk.core.change import Stage


def run(harness: Harness) -> None:
    while True:
        try:
            harness.run()
        except Killed:
            harness.start_desk()
        else:
            return


def until_the_watch(harness: Harness) -> int:
    """With a risk officer, and with a mistake that has to be corrected first."""
    broken = repository("20 000.00") | {"cases.yaml": "cases: []\n"}
    number = harness.propose(broken)
    run(harness)
    harness.person(AUTHOR).commit("rule-1", repository("20 000.00"), "Виправлено")
    run(harness)
    harness.approve(number)
    run(harness)
    harness.approve_risk(number)
    run(harness)
    harness.merge(number)
    run(harness)
    harness.documents(harness.test)
    run(harness)
    assert harness.stage(number) is Stage.WATCH
    return number


def kept(harness: Harness) -> None:
    number = until_the_watch(harness)
    harness.documents(harness.production, 50_000, 50_000, 50_000)
    harness.clock.forward(minutes=61)
    run(harness)
    assert harness.stage(number) is Stage.DONE


def rolled_back(harness: Harness) -> None:
    number = until_the_watch(harness)
    harness.documents(harness.production, *[1_500_000] * 9)
    run(harness)
    assert harness.stage(number) is Stage.ROLLED_BACK


def declined(harness: Harness) -> None:
    number = harness.propose(repository("20 000.00"))
    run(harness)
    harness.person(AUTHOR).decline(number)
    run(harness)
    assert harness.stage(number) is Stage.DECLINED


def outcome(harness: Harness) -> dict[str, object]:
    """Everything that anybody can see in the end."""
    seen = {
        "bank": [
            (switch.digest, switch.reason)
            for bank in (harness.test, harness.production)
            for switch in bank.switches()
        ],
        "issues": [
            (issue.type, issue.status, issue.summary, issue.description)
            for issue in harness.jira.issues.values()
        ],
        "comments in Jira": [
            comment["body"] for issue in harness.jira.issues.values() for comment in issue.comments
        ],
        "comments in Bitbucket": [
            comment.text
            for pull_request in harness.bitbucket.pull_requests.values()
            for comment in pull_request.comments.values()
        ],
        "builds": [
            {key: (build["state"], build["description"]) for key, build in builds.items()}
            for builds in harness.bitbucket.builds.values()
        ],
        "pages": {page.title: page.body for page in harness.confluence.pages.values()},
        "record": harness.change(1).model_dump(exclude={"revision", "release"}),
    }
    return {what: _without_numbers(one) for what, one in seen.items()}


def _without_numbers(seen: object) -> str:
    """A desk that dies right after it took a number for a release takes another one next time.
    Events have numbers too, and Jira's comments carry them as marks. Commits depend on the time."""
    text = re.sub(r"\b[0-9a-f]{40}\b", "commit", str(seen))
    return re.sub(r"(елізу? №|<td>№|release-|rule-desk-|<tr><td>)\d+", r"\1N", text)


@pytest.mark.parametrize(
    ("scenario", "covered"), [(kept, None), (rolled_back, until_the_watch), (declined, None)]
)
def test_a_kill_changes_nothing(
    scenario: Callable[[Harness], None], covered: Callable[[Harness], object] | None
) -> None:
    """`covered` is the beginning of the scenario, if another one begins the same way."""
    first = new_harness()
    if covered is not None:
        covered(first)
    undisturbed = new_harness()
    scenario(undisturbed)
    expected, writes = outcome(undisturbed), undisturbed.faults.writes
    different = []
    for number in range(len(first.faults.writes) + 1, len(writes) + 1):
        last_write = writes[number - 1]
        harness = new_harness()
        harness.faults.kill_after = number
        scenario(harness)
        found = outcome(harness)
        if wrong := [what for what in expected if found[what] != expected[what]]:
            different.append((number, last_write, wrong))
    assert different == []
    assert len(writes) > 15, writes
