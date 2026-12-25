"""What the programs accept as their settings, and what they say when something is wrong."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ruledesk import settings
from ruledesk.core.change import Stage
from ruledesk.serving import Address
from ruledesk.settings import (
    DeskSettings,
    EngineSettings,
    ProductionSettings,
    SettingsError,
    SetupSettings,
    load,
)

SECRET = "s" * 32
DESK = {
    "RULE_DESK_PRODUCTION_DSN": "bank:1521/PRODUCTION",
    "RULE_DESK_PRODUCTION_PASSWORD": "production password",
    "RULE_DESK_TEST_DSN": "bank:1521/TEST",
    "RULE_DESK_TEST_PASSWORD": "test password",
    "RULE_DESK_REGISTRY_DSN": "desk:1521/REGISTRY",
    "RULE_DESK_REGISTRY_PASSWORD": "registry password",
    "RULE_DESK_JIRA_URL": "http://jira.internal:8080/jira/",
    "RULE_DESK_JIRA_PUBLIC_URL": "https://jira.example",
    "RULE_DESK_JIRA_TOKEN": "jira token",
    "RULE_DESK_JIRA_SECRET": SECRET,
    "RULE_DESK_JIRA_PROJECT": "RULE",
    "RULE_DESK_JIRA_STATUSES": json.dumps({"approval": "Чекає", "approved": "Погоджено"}),
    "RULE_DESK_BITBUCKET_URL": "https://git.example",
    "RULE_DESK_BITBUCKET_TOKEN": "bitbucket token",
    "RULE_DESK_BITBUCKET_SECRET": SECRET,
    "RULE_DESK_BITBUCKET_PROJECT": "RULES",
    "RULE_DESK_BITBUCKET_REPOSITORY": "posting",
    "RULE_DESK_CONFLUENCE_URL": "https://wiki.example",
    "RULE_DESK_CONFLUENCE_TOKEN": "confluence token",
    "RULE_DESK_CONFLUENCE_SPACE": "BANK",
    "RULE_DESK_CONFLUENCE_HOME_PAGE": "Правила",
}


@pytest.fixture
def desk(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    for name, value in DESK.items():
        monkeypatch.setenv(name, value)
    return monkeypatch


def test_test_and_production_are_two_databases(desk: pytest.MonkeyPatch) -> None:
    desk.setenv("RULE_DESK_TEST_DSN", "BANK:1521/production")
    with pytest.raises(SettingsError, match="test and production are the same database"):
        load(DeskSettings)


def test_a_desk_gets_its_settings_from_the_environment(desk: pytest.MonkeyPatch) -> None:
    desk.setenv("RULE_DESK_WEBHOOKS_ADDRESS", "0.0.0.0:80")
    found = load(DeskSettings)
    login = found.production.login
    assert (login.user, login.schema, login.password) == ("DESK", "BANK", "production password")
    assert found.registry.login.schema == "REGISTRY"
    assert found.jira.base == "http://jira.internal:8080/jira"
    assert found.jira.names.statuses[Stage.APPROVED] == "Погоджено"
    assert found.webhooks_address == Address("0.0.0.0", 80)  # noqa: S104 - a value, nobody listens
    assert found.addresses.issue("RULE-1") == "https://jira.example/browse/RULE-1"
    assert found.addresses.page("7") == "https://wiki.example/pages/viewpage.action?pageId=7"
    assert found.addresses.pull_request(3).startswith("https://git.example/projects/RULES/repos/")


def test_a_secret_can_be_a_file(desk: pytest.MonkeyPatch, tmp_path: Path) -> None:
    desk.delenv("RULE_DESK_JIRA_TOKEN")
    (tmp_path / "RULE_DESK_JIRA_TOKEN").write_text("from a file\n")
    (tmp_path / "of_another_program").write_text("not ours")
    desk.setitem(DeskSettings.model_config, "secrets_dir", tmp_path)
    assert load(DeskSettings).jira.token.get_secret_value() == "from a file"


def test_a_rollback_needs_one_database_and_nothing_else(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in ("RULE_DESK_PRODUCTION_DSN", "RULE_DESK_PRODUCTION_PASSWORD"):
        monkeypatch.setenv(name, DESK[name])
    assert load(ProductionSettings).production.dsn == "bank:1521/PRODUCTION"


def test_what_is_missing_is_named_all_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RULE_DESK_JIRA_URL", "https://jira.example")
    with pytest.raises(SettingsError) as error:
        load(DeskSettings)
    problems = str(error.value).splitlines()
    assert "RULE_DESK_PRODUCTION: Field required" in problems
    assert "RULE_DESK_JIRA_TOKEN: Field required" in problems
    assert "RULE_DESK_BITBUCKET: Field required" in problems


@pytest.mark.parametrize(
    ("name", "value", "message"),
    [
        ("RULE_DESK_POL_SECONDS", "30", "no such setting: RULE_DESK_POL_SECONDS"),
        ("RULE_DESK_JIRA_URLL", "https://x", "RULE_DESK_JIRA_URLL: Extra inputs"),
        ("RULE_DESK_JIRA_URL", "jira.example", "RULE_DESK_JIRA_URL: "),
        ("RULE_DESK_JIRA_SECRET", "short", "RULE_DESK_JIRA_SECRET: "),
        ("RULE_DESK_JIRA_TOKEN", "", "RULE_DESK_JIRA_TOKEN: "),
        ("RULE_DESK_JIRA_PROJECT", "rule", "RULE_DESK_JIRA_PROJECT: "),
        ("RULE_DESK_JIRA_STATUSES", '{"approved": "Готово"}', "need a status each"),
        ("RULE_DESK_JIRA_STATUSES", '{"approval": "Є", "approved": "Є"}', "need a status each"),
        ("RULE_DESK_JIRA_STATUSES", '{"aproved": "Готово"}', "RULE_DESK_JIRA_STATUSES_APROVED"),
        ("RULE_DESK_JIRA_STATUSES", '{"approval', "RULE_DESK_JIRA_STATUSES: Value error, has to"),
        ("RULE_DESK_JIRA", "{}", "no such setting: RULE_DESK_JIRA"),
        ("RULE_DESK_POLL_SECONDS", "0", "RULE_DESK_POLL_SECONDS: "),
        ("RULE_DESK_WEBHOOKS_ADDRESS", "8700", "has to look like 127.0.0.1:8700"),
        ("RULE_DESK_LOG_LEVEL", "info", "RULE_DESK_LOG_LEVEL: "),
        ("RULE_DESK_ADMIN_JIRA_TOKEN", "x", "no such setting: RULE_DESK_ADMIN_JIRA_TOKEN"),
    ],
)
def test_a_wrong_setting_is_named(
    desk: pytest.MonkeyPatch, name: str, value: str, message: str
) -> None:
    desk.setenv(name, value)
    with pytest.raises(SettingsError) as error:
        load(DeskSettings)
    assert message in str(error.value)


def test_no_error_shows_a_secret(desk: pytest.MonkeyPatch) -> None:
    desk.setenv("RULE_DESK_JIRA_SECRET", "too short")
    desk.setenv("RULE_DESK_PRODUCTION_PASSWORDS", "hunter2")
    with pytest.raises(SettingsError) as error:
        load(DeskSettings)
    assert "too short" not in str(error.value)
    assert "hunter2" not in str(error.value)
    assert "production password" not in repr(load_without(desk, "RULE_DESK_PRODUCTION_PASSWORDS"))


def load_without(environment: pytest.MonkeyPatch, *names: str) -> DeskSettings:
    for name in names:
        environment.delenv(name)
    environment.setenv("RULE_DESK_JIRA_SECRET", SECRET)
    return load(DeskSettings)


def test_other_commands_know_the_names_they_do_not_use(desk: pytest.MonkeyPatch) -> None:
    desk.setenv("RULE_DESK_ADMIN_JIRA_TOKEN", "x")
    with pytest.raises(SettingsError, match="no such setting"):
        load(ProductionSettings)
    assert load(ProductionSettings, allowed=SetupSettings).production.user == "DESK"


def test_an_engine_needs_a_database(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(SettingsError, match="RULE_ENGINE_DATABASE: Field required"):
        load(EngineSettings)
    monkeypatch.setenv("RULE_ENGINE_DATABASE_DSN", "bank:1521/TEST")
    monkeypatch.setenv("RULE_ENGINE_DATABASE_PASSWORD", "p")
    assert load(EngineSettings).database.login.user == "ENGINE"


def test_the_folder_for_secrets_is_the_one_of_containers() -> None:
    assert Path("/run/secrets") == settings.SECRETS_FOLDER
