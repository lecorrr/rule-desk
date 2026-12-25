"""What the desk needs from the outside, in its own words. The adapters provide it."""

from __future__ import annotations

from typing import Protocol

from ruledesk.core.change import Rollout
from ruledesk.core.flow import InForce
from ruledesk.core.model import RuleSet
from ruledesk.errors import RuleDeskError


class SwitchRejectedError(RuleDeskError):
    """The bank's database did not switch the rules: others are in force than the desk thought."""


# --- the bank


class RuleStore(Protocol):
    """The rules in one database of the bank, and the way to switch them."""

    def in_force(self) -> InForce | None: ...

    def rules(self, digest: str) -> RuleSet: ...

    def switches(self) -> list[InForce]:
        """All there were, the first one first. The last one is in force."""

    def start(self, rules: RuleSet, reason: str) -> Rollout:
        """The first rules of an environment that has none."""

    def roll_out(self, release: int, rules: RuleSet, expected: str, reason: str) -> Rollout:
        """Puts a release in force in the place of `expected`. Can be repeated: it happens once."""

    def roll_back(self, release: int, rules: RuleSet, expected: str, reason: str) -> Rollout:
        """Puts `rules` in force again, which the release had replaced. Its own are `expected`."""
