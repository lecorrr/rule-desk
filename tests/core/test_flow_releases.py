"""The next step of a release, and what the record makes of switches that people did."""

from flows import change

from ruledesk.core.change import (
    Change,
    Release,
    Stage,
)
from ruledesk.core.flow import (
    expected_base,
)


def test_the_base_of_a_check_is_what_will_be_in_force() -> None:
    def coming(stage: Stage, number: int) -> Change:
        release = Release(number=number, commit="c", digest=f"rules {number}", base="old")
        return change(stage, number, release=release)

    assert expected_base([], "now") == "now"
    waiting = [coming(Stage.SCHEDULED, 9), coming(Stage.WATCH, 8)]
    assert expected_base(waiting, "now") == "rules 9"
    ended = [coming(Stage.ROLLED_BACK, 9), coming(Stage.DONE, 8), coming(Stage.ABORTED, 7)]
    assert expected_base(ended, "now") == "now"
