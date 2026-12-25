"""What the programs accept as their settings, and what they say when something is wrong."""

from __future__ import annotations

from pathlib import Path

import pytest

from ruledesk import settings
from ruledesk.settings import (
    EngineSettings,
    SettingsError,
    load,
)


def test_an_engine_needs_a_database(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(SettingsError, match="RULE_ENGINE_DATABASE: Field required"):
        load(EngineSettings)
    monkeypatch.setenv("RULE_ENGINE_DATABASE_DSN", "bank:1521/TEST")
    monkeypatch.setenv("RULE_ENGINE_DATABASE_PASSWORD", "p")
    assert load(EngineSettings).database.login.user == "ENGINE"


def test_the_folder_for_secrets_is_the_one_of_containers() -> None:
    assert Path("/run/secrets") == settings.SECRETS_FOLDER
