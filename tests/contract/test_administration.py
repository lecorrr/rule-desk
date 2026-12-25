"""What an administrator sets up once in the products."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from world import ADMIN, DESK, World

from ruledesk.adapters.administration import (
    BitbucketAdministration,
    Finding,
    JiraAdministration,
    State,
)
from ruledesk.adapters.jira import Project
from ruledesk.core.change import Stage
from ruledesk.ports import RejectedError

SECRET = "s" * 32
URL = "https://rule-desk.example/webhooks"
THERE, DONE, MISSING = State.THERE, State.DONE, State.MISSING


def bitbucket(world: World, login: str = ADMIN) -> BitbucketAdministration:
    project, repository = world.workspace.repository
    return BitbucketAdministration(world.rest("Bitbucket", login), project, repository, "main")


def jira(world: World, login: str = ADMIN, approved: str | None = None) -> JiraAdministration:
    workspace = world.workspace
    statuses = {
        Stage.APPROVAL: workspace.waiting_status,
        Stage.APPROVED: approved or workspace.approved_status,
    }
    project = Project(workspace.project, statuses, "emergency", workspace.incident_type)
    return JiraAdministration(world.rest("Jira", login), project)


def steps(world: World, name: str, *, apply: bool) -> Iterator[Finding]:
    code, tracker = bitbucket(world), jira(world)
    yield code.webhook(f"{URL}/{name}/bitbucket", SECRET, apply=apply)
    yield code.required_builds((f"{name}-check", f"{name}-approval"), apply=apply)
    yield code.own_commits_only(apply=apply)
    yield tracker.webhook(f"{URL}/{name}/jira", SECRET, apply=apply)


def test_every_step_can_be_repeated(world: World, name: str) -> None:
    before = {finding.what: finding.state for finding in steps(world, name, apply=False)}
    assert set(before.values()) <= {THERE, MISSING}
    assert list(before.values())[:2] == [MISSING, MISSING]
    done = {finding.what: finding.state for finding in steps(world, name, apply=True)}
    assert done == {what: DONE if state is MISSING else THERE for what, state in before.items()}
    for apply in (False, True):
        assert {finding.state for finding in steps(world, name, apply=apply)} == {THERE}


def test_another_address_moves_the_webhook(world: World, name: str) -> None:
    for administration in (bitbucket(world), jira(world)):
        administration.webhook(f"{URL}/{name}/old", SECRET, apply=True)
        moved = f"{URL}/{name}/new"
        assert administration.webhook(moved, SECRET, apply=False).state is MISSING
        assert administration.webhook(moved, SECRET, apply=True).state is DONE
        assert administration.webhook(moved, SECRET, apply=False).state is THERE


def test_a_name_that_the_workflow_does_not_have_is_found(world: World, name: str) -> None:
    assert {finding.state for finding in jira(world).names()} == {THERE}
    missing = [one for one in jira(world, approved=name).names() if one.state is MISSING]
    assert [one.what for one in missing] == [f"Jira: статус «{name}»"]


def test_the_account_of_the_desk_is_no_administrator(world: World, name: str) -> None:
    for administration in (bitbucket(world, DESK), jira(world, DESK)):
        with pytest.raises(RejectedError) as refused:
            administration.webhook(f"{URL}/{name}", SECRET, apply=True)
        assert refused.value.status in (401, 403)
