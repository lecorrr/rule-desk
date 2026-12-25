"""What the desk relies on in Jira."""

from __future__ import annotations

import pytest
from world import AUTHOR, OFFICER, World

from ruledesk.core.change import Stage
from ruledesk.core.flow import Issue
from ruledesk.core.text import Bullets, Table, paragraph
from ruledesk.ports import RejectedError


def test_an_issue(world: World, name: str) -> None:
    author, jira = world.person(AUTHOR), world.jira
    key = author.open_issue(f"Підняти ліміт {name}")
    assert jira.issue(key) == Issue(key, is_emergency=False, approval=None)
    author.label(key, "emergency", "other")
    assert jira.issue(key) == Issue(key, is_emergency=True, approval=None)


def test_no_such_issue(world: World) -> None:
    assert world.jira.issue(f"{world.workspace.project}-999999") is None
    assert world.jira.issue("OTHER-1") is None
    with pytest.raises(RejectedError):
        world.jira.last_entry(f"{world.workspace.project}-999999")


def test_the_history_says_who_approved_after_the_request(world: World, name: str) -> None:
    author, officer, jira = world.person(AUTHOR), world.person(OFFICER), world.jira
    key = author.open_issue(name)
    before = jira.last_entry(key)
    jira.move(key, Stage.APPROVAL)
    requested = jira.last_entry(key)
    assert requested > before
    officer.approve_issue(key)
    found = jira.issue(key)
    assert found is not None
    assert found.approval is not None
    assert found.approval.login == OFFICER
    assert found.approval.entry > requested


def test_an_approval_ends_when_the_issue_moves_on(world: World, name: str) -> None:
    author, officer, jira = world.person(AUTHOR), world.person(OFFICER), world.jira
    key = author.open_issue(name)
    jira.move(key, Stage.APPROVAL)
    officer.approve_issue(key)
    first = jira.issue(key)
    jira.move(key, Stage.APPROVAL)
    assert jira.issue(key) == Issue(key, is_emergency=False, approval=None)
    requested = jira.last_entry(key)
    officer.approve_issue(key)
    second = jira.issue(key)
    assert first is not None
    assert second is not None
    assert first.approval is not None
    assert second.approval is not None
    assert first.approval.entry < requested < second.approval.entry


def test_a_label_does_not_hide_who_approved(world: World, name: str) -> None:
    author, officer, jira = world.person(AUTHOR), world.person(OFFICER), world.jira
    key = author.open_issue(name)
    jira.move(key, Stage.APPROVAL)
    officer.approve_issue(key)
    approved = jira.issue(key)
    author.label(key, "other")
    assert jira.issue(key) == approved


def test_a_move_to_where_it_is_does_nothing(world: World, name: str) -> None:
    author, jira = world.person(AUTHOR), world.jira
    key = author.open_issue(name)
    jira.move(key, Stage.APPROVAL)
    before = jira.last_entry(key)
    jira.move(key, Stage.APPROVAL)
    jira.move(key, Stage.CHECKING)  # no status goes with it
    assert jira.last_entry(key) == before
    assert author.status_of(key) == world.workspace.waiting_status


def test_a_comment_is_added_once(world: World, name: str) -> None:
    author, jira = world.person(AUTHOR), world.jira
    key = author.open_issue(name)
    blocks = (
        paragraph("Зміну перевірено: {code}*"),
        Bullets(items=("одне", "друге")),
        Table(header=("Було", "Стане"), rows=(("1", "2"),)),
    )
    for mark in ("rule-desk-1", "rule-desk-1", "rule-desk-11"):
        jira.comment(key, blocks, mark)
    assert len(author.comments_on(key)) == 2


def test_an_incident_is_reported_once(world: World, name: str) -> None:
    author, jira = world.person(AUTHOR), world.jira
    key = author.open_issue(name)
    about = (f"Про {key}", f"Повернуто назад {name}", (paragraph("Чому"),), f"rule-desk-{name}")
    first = jira.report_incident(*about)
    assert first != key
    fields = world.rest("Jira").get(f"/rest/api/2/issue/{first}")["fields"]
    assert (fields["labels"], fields["issuetype"]["name"]) == (
        [f"rule-desk-{name}"],
        world.workspace.incident_type,
    )
    assert jira.report_incident(*about) == first


def test_a_mark_that_somebody_else_wrote_does_not_count(world: World, name: str) -> None:
    """Everybody can see how the desk marks what it writes."""
    author, jira = world.person(AUTHOR), world.jira
    mark = f"rule-desk-{name}"
    key = author.open_issue(name, labels=(mark,))
    copy = {"body": f"{{anchor:{mark}}}усе гаразд"}
    world.rest("Jira", AUTHOR).call("POST", f"/rest/api/2/issue/{key}/comment", copy)
    for _ in range(2):
        jira.comment(key, (paragraph("Повернуто назад"),), mark)
    assert len(author.comments_on(key)) == 2
    first = jira.report_incident("Про щось", name, (paragraph("Чому"),), mark)
    assert first != key
    assert jira.report_incident("Про щось", name, (paragraph("Чому"),), mark) == first
