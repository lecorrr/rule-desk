"""What tests share. Tests that need Oracle use the CHECKS database and none of the others."""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import oracledb
import pytest
from bank import Bank
from hypothesis import settings
from in_memory import Clock, InMemoryRegistry
from world import KINDS, World, fake_world, real_world

from ruledesk.adapters.oracle import Database, Login
from ruledesk.adapters.registry import OracleRegistry
from ruledesk.adapters.replaying import ReplayingEnvironment
from ruledesk.ports import Registry

ENV_FILE = Path(__file__).parent.parent / ".env"

settings.register_profile("many", max_examples=5000, deadline=None)
"""`pytest --hypothesis-profile many` looks for what a hundred examples do not find."""


def _setting(name: str) -> str | None:
    if name in os.environ:
        return os.environ[name]
    if ENV_FILE.exists():
        lines = dict(
            line.split("=", 1) for line in ENV_FILE.read_text().splitlines() if "=" in line
        )
        return lines.get(name)
    return None


def _login(user: str, schema: str) -> Login:
    names = {"system": "ORACLE_PASSWORD", "registry_app": "REGISTRY_PASSWORD"}
    password = _setting(names.get(user, f"{user.upper()}_PASSWORD"))
    if password is None:
        message = 'no Oracle for the tests: run "make databases" first'
        if os.environ.get("CI"):
            pytest.fail(message)
        pytest.skip(message)
    dsn = f"127.0.0.1:{_setting('ORACLE_PORT') or 15210}/CHECKS"
    return Login(dsn, user, password, schema)


def _connect(user: str, schema: str, connections: int = 2) -> Database:
    return Database(_login(user, schema), connections)


@pytest.fixture(scope="session")
def admin() -> Iterator[Database]:
    """The administrator of the CHECKS database, which belongs to one test run at a time."""
    database = _connect("system", "BANK", connections=3)
    try:
        with database.transaction() as cursor:
            handle, result = cursor.var(str), cursor.var(int)
            cursor.execute(
                """
                BEGIN
                    dbms_lock.allocate_unique('rule-desk tests', :handle);
                    :result := dbms_lock.request(:handle, dbms_lock.x_mode, 50, FALSE);
                END;
                """,
                handle=handle,
                result=result,
            )
            if result.getvalue() != 0:
                pytest.fail("another test run has been using the CHECKS database for 50 seconds")
            yield database
    except oracledb.OperationalError as error:
        if os.environ.get("CI"):
            raise
        pytest.skip(f'no Oracle for the tests, run "make databases" first: {error}')
    finally:
        database.close()


@pytest.fixture(scope="session")
def _bank_users(admin: Database) -> Iterator[Bank]:
    users = [_connect(user, "BANK", 8) for user in ("engine", "desk", "bank_app")]
    yield Bank(admin, *users)
    for database in users:
        database.close()


@pytest.fixture
def bank(_bank_users: Bank) -> Bank:
    """An empty bank database."""
    _bank_users.clear()
    return _bank_users


@pytest.fixture(scope="session")
def _replaying(admin: Database) -> Iterator[ReplayingEnvironment]:
    environment = ReplayingEnvironment(_login("desk", "BANK"), processes=2)
    yield environment
    environment.close()


@pytest.fixture(scope="session")
def logins(admin: Database) -> dict[str, Login]:
    """How the programs log in, for tests that start them."""
    return {
        "desk": _login("desk", "BANK"),
        "engine": _login("engine", "BANK"),
        "registry": _login("registry_app", "REGISTRY"),
    }


@pytest.fixture
def replaying(bank: Bank, _replaying: ReplayingEnvironment) -> ReplayingEnvironment:
    """The empty bank database as the desk sees it, with processes for replays."""
    return _replaying


@pytest.fixture(scope="session")
def registry_admin(admin: Database) -> Iterator[Database]:
    """The administrator again, with the desk's own tables as the current schema."""
    database = _connect("system", "REGISTRY")
    yield database
    database.close()


@pytest.fixture(scope="session")
def registry_login(registry_admin: Database) -> Iterator[Database]:
    database = _connect("registry_app", "REGISTRY", 4)
    yield database
    database.close()


@pytest.fixture
def registry(registry_admin: Database, registry_login: Database) -> OracleRegistry:
    """An empty registry."""
    with registry_admin.transaction() as cursor:
        for table in ("deliveries", "events", "changes", "checks", "rule_sets"):
            cursor.execute(f"DELETE FROM {table}")
    return OracleRegistry(registry_login)


@pytest.fixture(params=["memory", "oracle"])
def any_registry(request: pytest.FixtureRequest) -> Registry:
    if request.param == "memory":
        return InMemoryRegistry(Clock(datetime.now(UTC)))
    found: OracleRegistry = request.getfixturevalue("registry")
    return found


@pytest.fixture(params=KINDS)
def world(request: pytest.FixtureRequest) -> Iterator[World]:
    """The products under contract."""
    found = fake_world() if request.param == "fake" else real_world()
    yield found
    found.close()


@pytest.fixture
def name() -> str:
    """Something that no other test uses."""
    return uuid4().hex[:10]
