"""A release from the merge to its end: test, a window in production, the watch, a rollback."""

from __future__ import annotations

from datetime import timedelta

import pytest
from harness import Harness, new_harness, rules
from samples import repository
from world import AUTHOR

from lab.fakes.jira import WAITING
from ruledesk.core.change import Stage
from ruledesk.core.messages import JOURNAL_PAGE, RULES_PAGE

BEFORE, AFTER = rules(), rules("2 000.00")


@pytest.fixture
def harness() -> Harness:
    return new_harness()


def in_force(harness: Harness) -> tuple[str, str]:
    """The digests on test and in production."""
    test, production = harness.test.in_force(), harness.production.in_force()
    assert test is not None
    assert production is not None
    return test.digest, production.digest


def comment(harness: Harness, number: int) -> str:
    (found,) = harness.person(AUTHOR).comments_in(number)
    return found


# --- the ordinary way


def test_a_release_is_tried_and_then_watched_before_it_is_kept(harness: Harness) -> None:
    number = harness.propose(repository("2 000.00"))
    harness.advance(number, Stage.TEST)
    assert in_force(harness) == (AFTER.digest, BEFORE.digest)
    harness.documents(harness.test, 100_000, 200_000)
    harness.run()
    assert harness.stage(number) is Stage.TEST, "two documents of three"
    harness.documents(harness.test, 100_000)
    harness.run()
    assert harness.stage(number) is Stage.WATCH, "the window is open, so production is next"
    assert in_force(harness) == (AFTER.digest, AFTER.digest)

    harness.documents(harness.production, 100_000, 100_000)
    harness.clock.forward(minutes=61)
    harness.run()
    assert harness.stage(number) is Stage.WATCH, "the hour is over, but two documents say little"
    harness.documents(harness.production, 100_000)
    harness.run()
    assert harness.stage(number) is Stage.DONE
    assert in_force(harness) == (AFTER.digest, AFTER.digest)


def test_everybody_can_read_how_it_went(harness: Harness) -> None:
    number = harness.propose(repository("2 000.00"))
    harness.advance(number, Stage.DONE)
    assert harness.issue(number).status == "Завершено"
    comments = harness.person(AUTHOR).comments_on("RULE-1")
    for step, expected in zip(
        comments,
        ("Зміну перевірено", "Погодили", "іде на тест", "Далі чекає", "діє в проді", "Завершено"),
        strict=True,
    ):
        assert expected in step
    assert "завершено" in comment(harness, number)
    pages = {page.title: page.body for page in harness.confluence.pages.values()}
    assert AFTER.digest[:12] in pages[RULES_PAGE]
    assert "сума до 2 000.00 грн включно" in pages[RULES_PAGE].replace("\u00a0", " ")
    assert "RULE-1" in pages[JOURNAL_PAGE]
    assert "завершено" in pages[JOURNAL_PAGE]


# --- windows and freezes


def test_production_waits_for_a_window(harness: Harness) -> None:
    number = harness.propose(repository("2 000.00"))
    harness.advance(number, Stage.TEST)
    harness.clock.forward(hours=5)  # 17:00 in Kyiv
    harness.documents(harness.test)
    harness.run()
    change = harness.change(number)
    assert change.stage is Stage.SCHEDULED
    assert change.waiting_for == ("вікна для змін у проді, 15.10.2026 10:00",)
    assert harness.issue(number).status == "Чекає вікна"
    harness.clock.forward(hours=17)
    harness.run()
    assert harness.stage(number) is Stage.WATCH


def test_an_emergency_goes_out_at_night(harness: Harness) -> None:
    number = harness.propose(repository("500.00"), labels=("emergency",))
    harness.run()
    assert "термінова" in str(harness.change(number).check)
    harness.approve_risk(number)
    harness.advance(number, Stage.TEST)
    harness.clock.forward(hours=11)
    harness.documents(harness.test)
    harness.run()
    assert harness.stage(number) is Stage.WATCH


def test_a_freeze_counts_from_the_moment_it_is_on_the_main_branch(harness: Harness) -> None:
    """It can be announced after the merge, for a release that is on its way already."""
    number = harness.propose(repository("2 000.00"))
    harness.advance(number, Stage.TEST)
    frozen = repository("2 000.00")["policy.yaml"] + (
        "freezes:\n  - {first: 2026-10-14, last: 2026-10-15, title: Кінець кварталу}\n"
    )
    harness.commit_to_main({"policy.yaml": frozen})
    harness.documents(harness.test)
    harness.run()
    assert harness.stage(number) is Stage.SCHEDULED
    assert "16.10.2026 10:00" in harness.change(number).waiting_for[0]


def test_production_does_not_change_while_the_policy_is_unreadable(harness: Harness) -> None:
    number = harness.propose(repository("2 000.00"))
    harness.advance(number, Stage.TEST)
    good = repository("2 000.00")["policy.yaml"]
    harness.commit_to_main({"policy.yaml": good.replace("minutes: 60", "minutes: багато")})
    harness.documents(harness.test)
    harness.run()
    change = harness.change(number)
    assert change.stage is Stage.SCHEDULED
    assert change.waiting_for == ("policy.yaml без помилок в основній гілці",)
    harness.commit_to_main({"policy.yaml": good})
    harness.run()
    assert harness.stage(number) is Stage.WATCH


def test_production_does_not_change_while_nobody_can_tell_about_a_freeze(harness: Harness) -> None:
    number = harness.propose(repository("2 000.00"))
    harness.advance(number, Stage.TEST)
    harness.documents(harness.test)
    with harness.down("Bitbucket"):
        harness.try_to_run()
        harness.clock.forward(hours=1)
        harness.try_to_run()
        assert harness.stage(number) is Stage.SCHEDULED
        assert in_force(harness) == (AFTER.digest, BEFORE.digest)
    harness.run()
    assert harness.stage(number) is Stage.WATCH


# --- what the watch sees


def test_a_surprise_rolls_the_release_back(harness: Harness) -> None:
    """Three times as many payments of this size as in any hour of the forecast."""
    number = harness.propose(repository("2 000.00"))
    harness.advance(number, Stage.WATCH)
    harness.documents(harness.production, *[150_000] * 3)
    harness.run()
    change = harness.change(number)
    assert change.stage is Stage.ROLLED_BACK
    assert change.waiting_for == ("пропущено м'якше, ніж раніше: 3 документи, прогноз допускав 2",)
    assert in_force(harness) == (AFTER.digest, BEFORE.digest)
    assert harness.issue(number).status == "Повернуто назад"

    incident = harness.incident(number)
    assert incident.type == "Інцидент"
    assert "прогноз допускав 2" in incident.description
    pages = {page.title: page.body for page in harness.confluence.pages.values()}
    assert "після повернення релізу №1" in pages[RULES_PAGE]
    assert "повернуто назад" in pages[JOURNAL_PAGE]


def test_an_engine_that_stopped_deciding_is_a_surprise(harness: Harness) -> None:
    number = harness.propose(repository("2 000.00"))
    harness.advance(number, Stage.WATCH)
    harness.production.send(harness.document(amount=100))
    harness.clock.forward(minutes=30)
    harness.run()
    assert harness.stage(number) is Stage.WATCH
    harness.clock.forward(minutes=2)
    harness.run()
    assert harness.stage(number) is Stage.ROLLED_BACK
    assert "документи не вирішуються" in harness.change(number).waiting_for[0]


def test_an_engine_that_decides_by_other_rules_is_a_surprise(harness: Harness) -> None:
    number = harness.propose(repository("2 000.00"))
    harness.advance(number, Stage.WATCH)
    harness.documents(harness.production, 100_000)
    harness.falsify(harness.production)
    harness.run()
    assert harness.stage(number) is Stage.ROLLED_BACK
    assert harness.change(number).waiting_for == ("рушій вирішив не за правилами: 1 документ",)


def test_such_an_engine_on_test_does_not_reach_production(harness: Harness) -> None:
    number = harness.propose(repository("2 000.00"))
    harness.advance(number, Stage.TEST)
    harness.documents(harness.test)
    harness.falsify(harness.test)
    harness.run()
    assert harness.stage(number) is Stage.ABORTED
    assert in_force(harness)[1] == BEFORE.digest


def test_the_watch_does_not_need_the_products(harness: Harness) -> None:
    """Bitbucket, Jira and Confluence are down in the worst hour of all."""
    number = harness.propose(repository("2 000.00"))
    harness.advance(number, Stage.WATCH)
    harness.documents(harness.production, *[150_000] * 3)
    with harness.down("Bitbucket", "Jira", "Confluence"):
        harness.try_to_run()
        assert in_force(harness)[1] == BEFORE.digest
        assert harness.stage(number) is Stage.ROLLED_BACK
        assert harness.issue(number).status == "Під наглядом", "Jira cannot know yet"
    harness.clock.forward(minutes=11)
    harness.run()
    assert harness.issue(number).status == "Повернуто назад"
    assert harness.incident(number).type == "Інцидент"


def one_on_test_and_a_younger_one_under_watch(harness: Harness) -> tuple[int, int]:
    older = harness.propose({"README.md": "Правила і їхні межі"})
    watched = harness.propose(repository("2 000.00"))
    harness.advance(watched, Stage.WATCH)
    harness.catch_up(older, repository("3 000.00"))
    harness.advance(older, Stage.APPROVED)
    harness.merge(older)
    harness.run()
    assert harness.stage(older) is Stage.TEST
    return older, watched


def test_the_deployer_runs_often_during_a_trial_and_a_watch(harness: Harness) -> None:
    """A surprise must not go on until the next poll, which may be a minute away."""
    assert harness.desk.deployer.run_once() is None
    number = harness.propose(repository("2 000.00"))
    harness.advance(number, Stage.APPROVED)
    assert harness.desk.deployer.run_once() is None
    harness.advance(number, Stage.TEST)
    assert harness.desk.deployer.run_once() == 5
    harness.advance(number, Stage.WATCH)
    assert harness.desk.deployer.run_once() == 5
    harness.advance(number, Stage.DONE)
    assert harness.desk.deployer.run_once() is None


def test_the_watch_comes_first(harness: Harness) -> None:
    one_on_test_and_a_younger_one_under_watch(harness)
    harness.documents(harness.test)
    harness.documents(harness.production, *[150_000] * 3)
    done = len(harness.faults.writes)
    harness.desk.deployer.run_once()
    assert harness.faults.writes[done] == "roll_back"


def test_the_watch_goes_on_when_test_is_broken(harness: Harness) -> None:
    _, watched = one_on_test_and_a_younger_one_under_watch(harness)
    harness.test.lose_rules()
    harness.documents(harness.production, *[150_000] * 3)
    harness.desk.deployer.run_once()
    assert harness.stage(watched) is Stage.ROLLED_BACK


# --- several changes at once


def test_changes_go_out_one_after_another(harness: Harness) -> None:
    first = harness.propose(repository("2 000.00"))
    harness.advance(first, Stage.TEST)
    second = harness.propose(repository("3 000.00"))
    harness.advance(second, Stage.APPROVED)
    change = harness.change(second)
    assert change.check is not None
    assert change.check.subject.base == AFTER.digest, "the first one will be in force by then"
    harness.merge(second)
    harness.run()
    assert "там зараз RULE-1" in harness.change(second).waiting_for[0]

    harness.documents(harness.test)
    harness.run()
    assert (harness.stage(first), harness.stage(second)) == (Stage.WATCH, Stage.TEST)
    harness.documents(harness.test)
    harness.run()
    assert harness.stage(second) is Stage.SCHEDULED
    assert "кінця попередньої зміни, RULE-1" in harness.change(second).waiting_for[0]

    harness.advance(first, Stage.DONE)
    assert harness.stage(second) is Stage.WATCH
    harness.advance(second, Stage.DONE)
    assert in_force(harness) == (rules("3 000.00").digest,) * 2


# --- comments, statuses and pages


def test_a_product_that_was_down_hears_everything_later(harness: Harness) -> None:
    number = harness.propose(repository("2 000.00"))
    with harness.down("Jira"):
        harness.try_to_run()
    harness.clock.forward(minutes=1)
    harness.advance(number, Stage.TEST)
    with harness.down("Confluence"):
        harness.documents(harness.test)
        harness.try_to_run()
        assert harness.stage(number) is Stage.WATCH
        assert harness.issue(number).status == "Під наглядом", "Jira does not wait for Confluence"
    harness.clock.forward(minutes=1)
    harness.run()
    pages = {page.title: page.body for page in harness.confluence.pages.values()}
    assert "під наглядом" in pages["Зміна правил, пул-реквест №1"]


def test_no_comment_is_written_twice(harness: Harness) -> None:
    number = harness.propose(repository("20 000.00"))
    harness.run()
    comments = harness.person(AUTHOR).comments_on("RULE-1")
    assert len(comments) == 1
    for _ in range(3):
        harness.clock.forward(minutes=5)
        harness.run()
    assert harness.person(AUTHOR).comments_on("RULE-1") == comments
    assert harness.issue(number).status == WAITING


def test_the_clock_of_the_bank_is_the_one_that_counts(harness: Harness) -> None:
    """The watch began when the database says so, whatever the desk's own clock thinks."""
    number = harness.propose(repository("2 000.00"))
    harness.advance(number, Stage.WATCH)
    release = harness.change(number).release
    assert release is not None
    assert release.production is not None
    assert release.production.since == harness.production.now()
    assert harness.change(number).updated_at - release.production.since < timedelta(minutes=1)
