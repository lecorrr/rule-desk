"""The next step of a change until its merge has become a release."""

import pytest
from flows import change
from pydantic import ValidationError

from ruledesk.core.change import (
    Stage,
)

# --- the merge


def test_a_record_refuses_a_field_that_it_does_not_have() -> None:
    with pytest.raises(ValidationError, match="stagee"):
        change(Stage.TEST).updated(stagee=Stage.DONE)
