"""What tests share. Tests that need Oracle use the CHECKS database and none of the others."""

from __future__ import annotations

from uuid import uuid4

import pytest
from hypothesis import settings

settings.register_profile("many", max_examples=5000, deadline=None)
"""`pytest --hypothesis-profile many` looks for what a hundred examples do not find."""


@pytest.fixture
def name() -> str:
    """Something that no other test uses."""
    return uuid4().hex[:10]
