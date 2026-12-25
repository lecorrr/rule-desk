"""Settings from the environment, checked once at the start.

A secret can also be a file named like its variable, in /run/secrets: variables can be read by
everybody who may inspect the container.
"""

from __future__ import annotations

from ruledesk.errors import RuleDeskError


class SettingsError(RuleDeskError):
    """Names every variable that is wrong or missing. Never shows a value."""
