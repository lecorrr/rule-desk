"""Settings from the environment, checked once at the start.

A secret can also be a file named like its variable, in /run/secrets: variables can be read by
everybody who may inspect the container.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    HttpUrl,
    SecretStr,
    ValidationError,
    model_validator,
)
from pydantic_settings import (
    BaseSettings,
    NestedSecretsSettingsSource,
    NoDecode,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

from ruledesk.adapters.addresses import WebAddresses
from ruledesk.adapters.jira import Project
from ruledesk.adapters.oracle import Login
from ruledesk.core.change import Stage
from ruledesk.errors import RuleDeskError
from ruledesk.serving import Address

SECRETS_FOLDER = Path("/run/secrets")


class SettingsError(RuleDeskError):
    """Names every variable that is wrong or missing. Never shows a value."""


def _address(value: object) -> object:
    if not isinstance(value, str):
        return value
    host, _, port = value.rpartition(":")
    if not host or not port.isdigit():
        raise ValueError("has to look like 127.0.0.1:8700")
    return Address(host, int(port))


type Text = Annotated[str, Field(min_length=1)]
type Secret = Annotated[SecretStr, Field(min_length=16)]


def _json(text: str) -> object:
    """pydantic-settings reads JSON as well, but does not say which variable is none."""
    try:
        return json.loads(text)
    except ValueError as error:
        raise ValueError(f"has to be JSON: {error}") from None


type Token = Annotated[SecretStr, Field(min_length=1)]
HostAndPort = Annotated[Address, NoDecode, BeforeValidator(_address)]


class _Part(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


# --- databases


class _Oracle(_Part):
    dsn: Text
    user: Text
    password: Token
    owner: Text
    """The user that owns the tables."""

    @property
    def login(self) -> Login:
        return Login(self.dsn, self.user, self.password.get_secret_value(), self.owner)


class BankForDesk(_Oracle):
    user: Text = "DESK"
    owner: Text = "BANK"


class BankForEngine(_Oracle):
    user: Text = "ENGINE"
    owner: Text = "BANK"


class RegistryDatabase(_Oracle):
    user: Text = "REGISTRY_APP"
    owner: Text = "REGISTRY"


# --- products


class _Product(_Part):
    url: HttpUrl
    """Where the desk reaches it."""
    public_url: HttpUrl | None = None
    """Where people reach it, if that is another address."""
    token: Token

    @property
    def base(self) -> str:
        return str(self.url).rstrip("/")

    @property
    def public_base(self) -> str:
        return str(self.public_url or self.url).rstrip("/")


class JiraSettings(_Product):
    secret: Secret
    """Of its webhook."""
    project: Annotated[str, Field(pattern=r"^[A-Z][A-Z0-9_]+$")]
    statuses: Annotated[dict[Stage, Text], NoDecode, BeforeValidator(_json)]
    """The status in the bank's workflow for each stage. A stage without one moves nothing."""
    emergency_label: Text = "emergency"
    incident_type: Text = "Інцидент"

    @model_validator(mode="after")
    def _an_approval_is_a_move(self) -> Self:
        asked, approved = (self.statuses.get(s) for s in (Stage.APPROVAL, Stage.APPROVED))
        if not asked or not approved or asked == approved:
            raise ValueError(
                "`approval` and `approved` need a status each: the risk officer approves by moving "
                "the issue from one to the other"
            )
        return self

    @property
    def names(self) -> Project:
        return Project(self.project, self.statuses, self.emergency_label, self.incident_type)


class BitbucketSettings(_Product):
    secret: Secret
    """Of its webhook."""
    project: Text
    repository: Text
    main_branch: Text = "main"


class ConfluenceSettings(_Product):
    space: Text
    home_page: Text
    """The pages of the desk go under this one. It has to exist."""


# --- programs


class _Settings(BaseSettings):
    model_config = SettingsConfigDict(
        frozen=True,
        extra="forbid",
        hide_input_in_errors=True,
        env_nested_delimiter="_",
        env_nested_max_split=1,
        secrets_dir=SECRETS_FOLDER,
        secrets_nested_delimiter="_",
        secrets_dir_missing="ok",
    )

    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    log_format: Literal["json", "text"] = "json"

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return init_settings, env_settings, NestedSecretsSettingsSource(file_secret_settings)


class EngineSettings(_Settings):
    model_config = SettingsConfigDict(env_prefix="RULE_ENGINE_")

    database: BankForEngine
    ops_address: HostAndPort = Address("127.0.0.1", 8702)
    batch: Annotated[int, Field(ge=1, le=1_000)] = 200
    """The most documents of one client in one transaction."""


class ProductionSettings(_Settings):
    """All that a person needs who rolls rules back, whatever else is down."""

    model_config = SettingsConfigDict(env_prefix="RULE_DESK_")

    production: BankForDesk


class DeskSettings(ProductionSettings):
    test: BankForDesk
    registry: RegistryDatabase
    jira: JiraSettings
    bitbucket: BitbucketSettings
    confluence: ConfluenceSettings
    webhooks_address: HostAndPort = Address("127.0.0.1", 8700)
    ops_address: HostAndPort = Address("127.0.0.1", 8701)
    poll_seconds: Annotated[int, Field(ge=5, le=3_600)] = 60
    replay_processes: Annotated[int, Field(ge=1, le=64)] = 2

    @model_validator(mode="after")
    def _test_is_not_production(self) -> Self:
        if self.test.dsn.casefold() == self.production.dsn.casefold():
            raise ValueError("test and production are the same database")
        return self

    @property
    def addresses(self) -> WebAddresses:
        return WebAddresses(
            jira=self.jira.public_base,
            bitbucket=self.bitbucket.public_base,
            confluence=self.confluence.public_base,
            project=self.bitbucket.project,
            repository=self.bitbucket.repository,
        )


class SetupSettings(DeskSettings):
    """The tokens of administrators. The running desk refuses to start with them."""

    webhooks_url: HttpUrl
    """Where Jira and Bitbucket reach the desk."""
    admin_jira_token: Token
    admin_bitbucket_token: Token


# --- loading


def load[S: _Settings](kind: type[S], allowed: type[_Settings] | None = None) -> S:
    """`allowed` has all names that may be there, when this program does not use them all."""
    prefix = str(kind.model_config.get("env_prefix", ""))
    if unknown := _unknown(prefix, allowed or kind):
        raise SettingsError(f"no such setting: {', '.join(unknown)}")
    try:
        return kind()
    except ValidationError as error:
        problems = [
            f"{_variable(prefix, one['loc'])}: {one['msg']}"
            for one in error.errors(include_url=False, include_input=False, include_context=False)
        ]
        raise SettingsError("\n".join(problems)) from None


def _variable(prefix: str, place: tuple[int | str, ...]) -> str:
    return prefix + ("_".join(str(part) for part in place).upper() or "*")


def _unknown(prefix: str, kind: type[_Settings]) -> list[str]:
    """A misspelt name would otherwise change nothing and say nothing. What is wrong inside of a
    part, pydantic says itself."""
    singles, parts = set(), []
    for name, field in kind.model_fields.items():
        if isinstance(field.annotation, type) and issubclass(field.annotation, _Part):
            parts.append(f"{prefix}{name}_".upper())
        else:
            singles.add(f"{prefix}{name}".upper())
    ours = {name.upper() for name in os.environ if name.upper().startswith(prefix)}
    return sorted(name for name in ours - singles if not name.startswith(tuple(parts)))
