"""Settings from the environment, checked once at the start.

A secret can also be a file named like its variable, in /run/secrets: variables can be read by
everybody who may inspect the container.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    SecretStr,
    ValidationError,
)
from pydantic_settings import (
    BaseSettings,
    NestedSecretsSettingsSource,
    NoDecode,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

from ruledesk.adapters.oracle import Login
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


class BankForEngine(_Oracle):
    user: Text = "ENGINE"
    owner: Text = "BANK"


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
