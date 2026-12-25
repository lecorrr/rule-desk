"""`python -m lab.demo`: a change that is kept, and one that is rolled back, from issue to end."""

from __future__ import annotations

import sys
from time import monotonic

from lab.scene import (
    CHECK_SECONDS,
    RULES,
    TEST_SECONDS,
    Scene,
    SceneError,
    as_seen,
    payment_to_a_stranger,
    play,
)

_KNOWN = "payee: {known_for_days: 30}\n      amount: {at_most: %s}"
_SMALL = "title: Невеликі суми будь-кому\n    action: post\n    when:\n      amount: {at_most: %s}"
_WATCH_SECONDS, _ALARM_SECONDS = 300, 30
_CLIENT = "99100001"
_STOLEN_PAYMENTS, _AT_ONCE = 300, 20


def require_new_lab(scene: Scene) -> None:
    rules = scene.author.file(RULES)
    if _KNOWN % "50 000.00" not in rules or _SMALL % "1 000.00" not in rules:
        raise SceneError("the demo needs a new lab, `make clean up` gives one")


def a_change_that_is_kept(scene: Scene) -> None:
    scene.say("--- A change that is kept")
    author, reviewer = scene.author, scene.reviewer
    title = "Давнім отримувачам до 60 000 грн без людини"
    issue = author.open_issue(title, "Чверть документів досі дивиться людина.")
    scene.say(f"{author.login} asks for it in {issue}: {title}")
    now = author.file(RULES)
    wanted = now.replace(_KNOWN % "50 000.00", _KNOWN % "60 000.00")
    broken = wanted.replace("at_most: 60 000.00", "at_mots: 60 000.00")
    number = author.propose(f"{issue} {title}", f"{issue}-known", {RULES: broken})
    scene.say(f"{author.login} opens pull request {number}, with a mistake in it")
    comment = scene.wait("the desk finds the mistake", scene.comment(number, RULES), CHECK_SECONDS)
    scene.quote(comment, "at_mots")

    author.commit(f"{issue}-known", {RULES: wanted}, "Описка")
    scene.say(f"{author.login} corrects it")
    scene.wait(
        "the forecast is there, and a second engineer is enough",
        scene.comment(number, "погодження другого інженера"),
        CHECK_SECONDS,
    )
    scene.merge_too_early("nobody can merge it yet", number)
    reviewer.approve(number)
    scene.say(f"{reviewer.login} approves")
    scene.merge(number)
    scene.wait("the rules are on test", scene.status(issue, "На тесті"), CHECK_SECONDS)
    scene.wait("they are in production", scene.status(issue, "Під наглядом"), TEST_SECONDS)
    scene.wait(
        "they are kept: everything went as forecast",
        scene.status(issue, "Завершено"),
        _WATCH_SECONDS,
    )


def a_change_that_is_rolled_back(scene: Scene) -> None:
    scene.say("--- A change that is rolled back")
    author, reviewer, officer = scene.author, scene.reviewer, scene.officer
    title = "Невеликі суми будь-кому до 5 000 грн"
    issue = author.open_issue(title, "Новим постачальникам теж.")
    scene.say(f"{author.login} asks for it in {issue}: {title}")
    wanted = author.file(RULES).replace(_SMALL % "1 000.00", _SMALL % "5 000.00")
    number = author.propose(f"{issue} {title}", f"{issue}-small", {RULES: wanted})
    scene.say(f"{author.login} opens pull request {number}")
    comment = scene.wait(
        "the impact is high, so a risk officer is asked in Jira",
        scene.comment(number, "погодження ризик-офіцера"),
        CHECK_SECONDS,
    )
    scene.quote(comment, "межа")
    scene.wait("the issue waits for them", scene.status(issue, "Чекає погодження"), CHECK_SECONDS)
    reviewer.approve(number)
    scene.say(f"{reviewer.login} approves")
    scene.merge_too_early("that is not enough", number)
    officer.approve_issue(issue)
    scene.say(f"{officer.login} approves in Jira")
    scene.merge(number)
    scene.wait("the rules are in production", scene.status(issue, "Під наглядом"), TEST_SECONDS)
    _use_a_stolen_key(scene, issue)


def _use_a_stolen_key(scene: Scene, issue: str) -> None:
    scene.say("somebody uses the stolen key of a client: payments of almost 5 000 to strangers")
    began = monotonic()
    sent: list[int] = []

    def is_rolled_back() -> str | None:
        if len(sent) < _STOLEN_PAYMENTS:
            stolen = [payment_to_a_stranger(_CLIENT, range(4_500, 5_000)) for _ in range(_AT_ONCE)]
            sent.extend(scene.bank.send(stolen))
        return scene.status(issue, "Повернуто назад")()

    scene.wait("the desk has rolled the rules back", is_rolled_back, _ALARM_SECONDS)
    took = monotonic() - began
    scene.quote(as_seen(scene.author.comments_on(issue)[-1]), "прогноз")
    statuses = scene.wait(
        "every one of those payments has its decision", scene.decided(sent), CHECK_SECONDS
    )
    counts = ", ".join(f"{count} {status}" for status, count in sorted(statuses.items()))
    scene.say(f"{took:.0f} s from the first of them: {len(sent)} payments, {counts}")
    scene.wait("an incident is open in Jira", lambda: scene.incidents(issue), CHECK_SECONDS)


if __name__ == "__main__":
    sys.exit(play(require_new_lab, a_change_that_is_kept, a_change_that_is_rolled_back))
