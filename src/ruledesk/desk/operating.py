"""What a person does by hand, past the running desk: each function is a command."""

from __future__ import annotations

from ruledesk.errors import RuleDeskError


class CommandError(RuleDeskError):
    """The command makes no sense now. Says why."""
