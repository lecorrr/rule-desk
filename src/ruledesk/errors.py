"""What every layer may raise."""


class RuleDeskError(Exception):
    """Says what is wrong in words that a person can act on. Any other error is a bug."""
