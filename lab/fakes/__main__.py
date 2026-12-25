"""`python -m lab.fakes`: Jira, Bitbucket and Confluence as one program.

What people and programs put in is kept in files, so a restart forgets nothing.
"""

from __future__ import annotations

from pathlib import Path

RULES = Path(__file__).parents[1] / "rules"
"""What the rules repository starts with."""
