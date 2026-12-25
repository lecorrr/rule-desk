"""What the desk relies on in its registry: in memory for the tests of the desk, and on Oracle."""

from __future__ import annotations

import time
from datetime import timedelta

import pytest
from changes import CHECK, FAILED, LONG_RULES, NEW, RELEASE, change, new
from samples import NOON

from ruledesk.core.change import (
    BEFORE_MERGE,
    UNDER_WAY,
    ApprovalRequest,
    DeliveryState,
    Stage,
    Target,
)
from ruledesk.core.text import Bullets, Heading, Link, Table, paragraph
from ruledesk.ports import Registry, StaleChangeError

COMMENT = (
    Heading(text="Заголовок"),
    paragraph("Текст ", Link(text="посилання", url="https://git/7")),
    Bullets(items=("один", Link(text="два", url="https://git/8"))),
    Table(header=("а", "б"), rows=(("1", Link(text="2", url="https://git/9")),)),
)


# --- changes


def test_a_change_comes_back_as_it_was(any_registry: Registry) -> None:
    saved = any_registry.save(change(Stage.WATCH), "під наглядом", COMMENT)
    assert saved == change(Stage.WATCH, revision=1)
    assert any_registry.change(7) == saved
    ((event),) = any_registry.events(7, after=0)
    assert (event.at, event.stage, event.summary) == (NOON, Stage.WATCH, "під наглядом")
    assert event.issue_comment == COMMENT
    assert any_registry.change(8) is None


def test_the_latest_state_is_found_by_its_stage(any_registry: Registry) -> None:
    first = any_registry.save(new(), "щось", None)
    second = any_registry.save(new(pull_request=8, check=FAILED), "щось", None)
    assert any_registry.changes(BEFORE_MERGE) == [first, second]
    moved = any_registry.save(second.model_copy(update={"stage": Stage.DECLINED}), "щось", None)
    assert moved.revision == 2
    assert any_registry.changes(BEFORE_MERGE) == [first]
    assert any_registry.changes({Stage.DECLINED}) == [moved]
    assert any_registry.changes(UNDER_WAY) == []


def test_releases_come_latest_first(any_registry: Registry) -> None:
    for number in (8, 9, 10):
        release = RELEASE.model_copy(update={"number": number})
        any_registry.save(change(Stage.DONE, pull_request=number, release=release), "щось", None)
    any_registry.save(new(), "щось", None)
    assert [found.pull_request for found in any_registry.releases(2)] == [10, 9]


def test_an_old_record_cannot_be_saved(any_registry: Registry) -> None:
    first = any_registry.save(new(), "щось", None)
    any_registry.save(first.model_copy(update={"title": "RULE-7 Нова назва"}), "щось", None)
    with pytest.raises(StaleChangeError):
        any_registry.save(first.model_copy(update={"title": "RULE-7 Інша назва"}), "щось", None)
    with pytest.raises(StaleChangeError):
        any_registry.save(new(), "щось", None)
    found = any_registry.change(7)
    assert found is not None
    assert found.title == "RULE-7 Нова назва"
    assert len(any_registry.events(7, after=0)) == 2, "a refused record left an event"


def test_release_numbers_only_grow(any_registry: Registry) -> None:
    first = any_registry.next_release()
    assert any_registry.next_release() > first


def test_a_check_and_its_comment_may_be_long(any_registry: Registry) -> None:
    """A month has some 700 hours, and in most of them a change of the rules changes something."""
    assert CHECK.impact is not None
    ((one,), forecast) = CHECK.impact.forecast.hours, CHECK.impact.forecast
    hours = tuple(one.model_copy(update={"start": NOON + timedelta(hours=n)}) for n in range(700))
    impact = CHECK.impact.model_copy(
        update={"forecast": forecast.model_copy(update={"hours": hours})}
    )
    check = CHECK.model_copy(update={"impact": impact})
    assert len(check.model_dump_json()) > 32_767
    comment = (paragraph("довга розповідь " * 3_000),)
    saved = any_registry.save(change(Stage.APPROVAL, check=check), "щось", comment)
    assert any_registry.change(7) == saved
    assert any_registry.events(7, after=0)[0].issue_comment == comment
    again = any_registry.save(saved.model_copy(update={"title": "х" * 40_000}), "ще щось", None)
    assert any_registry.change(7) == again
    assert again.check == check


def test_rules_may_be_long(any_registry: Registry) -> None:
    assert len(LONG_RULES.content) > 32_767
    any_registry.save_rules(LONG_RULES)
    assert any_registry.rules(LONG_RULES.digest) == LONG_RULES


def test_rules_are_kept_once(any_registry: Registry) -> None:
    assert any_registry.rules(NEW.digest) is None
    any_registry.save_rules(NEW)
    any_registry.save_rules(NEW)
    assert any_registry.rules(NEW.digest) == NEW


# --- deliveries


def test_a_delivery_is_pending_until_the_product_has_the_latest(any_registry: Registry) -> None:
    saved = any_registry.save(new(), "щось", None)
    ((delivery),) = any_registry.pending_deliveries(Target.JIRA)
    assert (delivery.pull_request, delivery.state, delivery.failures) == (7, DeliveryState(), 0)
    state = DeliveryState(
        event=3, approval_request=ApprovalRequest(subject=CHECK.subject, entry=40)
    )
    any_registry.mark_delivered(7, Target.JIRA, 1, state)
    assert any_registry.pending_deliveries(Target.JIRA) == []
    assert any_registry.delivery_state(7, Target.JIRA) == state
    assert any_registry.delivery_state(7, Target.BITBUCKET) == DeliveryState()
    assert [d.pull_request for d in any_registry.pending_deliveries(Target.BITBUCKET)] == [7]

    any_registry.save(saved, "щось", None)
    ((delivery),) = any_registry.pending_deliveries(Target.JIRA)
    assert delivery.state.event == 3
    any_registry.mark_delivered(7, Target.JIRA, 2, delivery.state)
    any_registry.mark_delivered(7, Target.JIRA, 1, DeliveryState())  # a late answer changes nothing
    assert any_registry.pending_deliveries(Target.JIRA) == []
    assert any_registry.delivery_state(7, Target.JIRA).event == 3


def test_a_failed_delivery_waits_before_the_next_try(any_registry: Registry) -> None:
    any_registry.save(new(), "щось", None)
    any_registry.save(new(pull_request=8), "щось", None)
    any_registry.mark_failed(7, Target.JIRA, "немає відповіді " * 100, wait_seconds=3600)
    any_registry.mark_failed(8, Target.JIRA, "немає відповіді", wait_seconds=0)
    time.sleep(0.01)
    pending = any_registry.pending_deliveries(Target.JIRA)
    assert [(delivery.pull_request, delivery.failures) for delivery in pending] == [(8, 1)]


def test_nothing_was_delivered_about_an_unknown_change(any_registry: Registry) -> None:
    assert any_registry.delivery_state(99, Target.JIRA) == DeliveryState()


# --- one desk


def test_only_one_desk_works(any_registry: Registry) -> None:
    with any_registry.desk_lock() as mine:
        assert mine is not None
        mine.check()
        with any_registry.desk_lock() as theirs:
            assert theirs is None
    with any_registry.desk_lock() as again:
        assert again is not None
