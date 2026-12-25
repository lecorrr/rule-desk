"""`python -m lab.drill <step>`: what people and clients do in `scripts/drill.sh`.

Between two steps the script takes away the desk and the three products, or brings them back.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Callable, Mapping
from datetime import UTC, datetime

from lab.bank.world import clients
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

_LABEL = "drill"
_SMALL = re.compile(r"(title: Невеликі суми будь-кому\n.*\n.*\n +amount: \{at_most: )([\d .]+)\}")
_LIMITS = ("1 200.00", "1 300.00")
"""The one that the main branch does not have. The rules of the last drill are still there."""
_AMOUNTS = range(1_050, 1_200)
"""More than production allows without a person, and less than the new rules allow."""
_ROLLBACK_SECONDS = 30


def change(scene: Scene) -> None:
    """A small one, for which a second engineer is enough."""
    author, reviewer = scene.author, scene.reviewer
    rules = author.file(RULES)
    found = _SMALL.search(rules)
    if found is None:
        raise SceneError(f"{RULES} has no rule for small amounts any more")
    limit = next(one for one in _LIMITS if one != found[2])
    title = f"Невеликі суми будь-кому до {limit} грн"
    issue = author.open_issue(title, labels=(_LABEL,))
    wanted = _SMALL.sub(rf"\g<1>{limit}}}", rules)
    number = author.propose(f"{issue} {title}", f"{issue}-drill", {RULES: wanted})
    scene.say(f"{author.login} opens pull request {number} for {issue}: {title}")
    scene.wait(
        "the forecast is there, and a second engineer is enough",
        scene.comment(number, "погодження другого інженера"),
        CHECK_SECONDS,
    )
    reviewer.approve(number)
    scene.merge(number)
    scene.wait("the rules are in production", scene.status(issue, "Під наглядом"), TEST_SECONDS)


def attack(scene: Scene) -> None:
    """Every client uses the same accounting program, and somebody has got into it."""
    everybody = clients(datetime.now(UTC).date())
    scene.say(f"a virus in an accounting program: {len(everybody)} clients pay a stranger each")
    sent = scene.bank.send([payment_to_a_stranger(one.code, _AMOUNTS) for one in everybody])
    statuses = scene.wait(
        "the engines have decided them, without the desk", scene.decided(sent), CHECK_SECONDS
    )
    posted = statuses["posted"]
    scene.say(f"{posted} of {len(sent)} payments went out")
    if posted < len(sent) / 2:
        raise SceneError(
            "the rules in production are not the bad ones, so this drill shows nothing"
        )


def rollback(scene: Scene) -> None:
    """Seen from outside: the engines leave the next such payment to a person."""
    client = clients(datetime.now(UTC).date())[0].code
    sent = scene.bank.send([payment_to_a_stranger(client, _AMOUNTS)])

    def is_left_to_a_person() -> bool:
        nonlocal sent
        statuses = scene.bank.statuses(sent)
        if statuses["posted"]:
            sent = scene.bank.send([payment_to_a_stranger(client, _AMOUNTS)])
        return statuses["in_review"] == 1

    scene.wait(
        "the old rules are back: the next one is left to a person",
        is_left_to_a_person,
        _ROLLBACK_SECONDS,
    )


def messages(scene: Scene) -> None:
    """Everybody hears of it, and nobody hears of it twice."""
    author = scene.author
    issue = author.labelled(_LABEL)[0]
    found = re.search(r"пул-реквест №(\d+)", as_seen(author.comments_on(issue)[0]))
    if found is None:
        raise SceneError(f"{issue} does not name its pull request")
    number = int(found[1])
    page = f"Зміна правил, пул-реквест №{number}"
    scene.wait(f"{issue} says so", scene.status(issue, "Повернуто назад"), CHECK_SECONDS)
    scene.wait("an incident is open", lambda: scene.incidents(issue), CHECK_SECONDS)
    scene.wait(
        f"pull request {number} says so", scene.comment(number, "повернуто назад"), CHECK_SECONDS
    )
    scene.wait("its page says so", lambda: "повернуто назад" in author.page(page), CHECK_SECONDS)

    comments, incidents = author.comments_on(issue), scene.incidents(issue)
    if len(set(comments)) < len(comments) or len(incidents) > 1:
        raise SceneError(f"something came twice: {comments}, {incidents}")
    if len(author.comments_in(number)) > 1:
        raise SceneError(f"pull request {number} has more than the one comment of the desk")
    scene.say(f"{len(comments)} comments in {issue}, one incident, and nothing came twice")


STEPS: Mapping[str, Callable[[Scene], None]] = {
    step.__name__: step for step in (change, attack, rollback, messages)
}


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m lab.drill", description=__doc__)
    parser.add_argument("step", choices=STEPS)
    return play(STEPS[parser.parse_args().step])


if __name__ == "__main__":
    sys.exit(main())
