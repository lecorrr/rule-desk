"""Two releases at once, of which one cannot wait."""

from __future__ import annotations

import pytest
from harness import Harness, new_harness, rules
from samples import repository

from ruledesk.core.change import Change, Stage
from ruledesk.core.messages import MAIN_DIFFERS

NOW, RAISED, STRICT = rules(), rules("2 000.00"), rules("500.00")


@pytest.fixture
def harness() -> Harness:
    """A freeze holds the raised limit."""
    harness = new_harness()
    frozen = repository()["policy.yaml"] + (
        "freezes:\n  - {first: 2026-10-01, last: 2026-10-20, title: Кінець кварталу}\n"
    )
    harness.commit_to_main({"policy.yaml": frozen})
    ordinary = harness.propose({"rules.yaml": repository("2 000.00")["rules.yaml"]})
    harness.advance(ordinary, Stage.SCHEDULED)
    assert ordinary == ORDINARY
    return harness


ORDINARY = 1


def digest_in_production(harness: Harness) -> str:
    found = harness.production.in_force()
    assert found is not None
    return found.digest


def start_emergency(harness: Harness) -> int:
    """The way of an emergency until it is in force on production."""
    files = {"rules.yaml": repository("500.00")["rules.yaml"]}
    number = harness.propose(files, "Стоп", labels=("emergency",))
    harness.run()
    harness.approve_risk(number)
    harness.advance(number, Stage.TEST)
    waiting = harness.change(ORDINARY)
    assert waiting.waiting_for == (
        f"кінця термінової зміни, {harness.issue(number).key}, вона йде першою",
    )
    harness.documents(harness.test)
    harness.run()
    assert harness.stage(number) is Stage.WATCH
    assert digest_in_production(harness) == STRICT.digest
    return number


def ended(harness: Harness) -> Change:
    harness.run()
    return harness.change(ORDINARY)


def test_an_emergency_overtakes_what_a_freeze_holds(harness: Harness) -> None:
    number = start_emergency(harness)
    check = harness.change(number).check
    assert check is not None
    assert check.subject.base == NOW.digest, "compared with what production really has"
    assert MAIN_DIFFERS in [remark.text for remark in check.remarks]
    harness.documents(harness.production, 40_000, 40_000, 40_000)
    harness.clock.forward(minutes=61)
    overtaken = ended(harness)
    assert harness.stage(number) is Stage.DONE
    assert overtaken.stage is Stage.ABORTED
    assert "її випередила термінова зміна" in overtaken.waiting_for[0]
    assert digest_in_production(harness) == STRICT.digest


def test_what_was_overtaken_goes_on_when_the_emergency_comes_back(harness: Harness) -> None:
    number = start_emergency(harness)
    harness.production.roll_back(2, NOW, STRICT.digest, "помилка")
    assert ended(harness).stage is Stage.SCHEDULED
    assert harness.stage(number) is Stage.ROLLED_BACK
    harness.clock.forward(days=8)
    assert ended(harness).stage is Stage.WATCH
    assert digest_in_production(harness) == RAISED.digest
