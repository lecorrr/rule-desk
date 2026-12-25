"""The scripts behind `make`: what they write, and that they stop when something fails."""

from __future__ import annotations

import os
import re
import shutil
import socket
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
DOCKER = """#!/usr/bin/env bash
call="${DATABASE:-} ${FOLDER:-} $*"
echo "$call" >> calls
[[ $call != "$FAILS" ]]
"""


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    shutil.copytree(ROOT / "scripts", tmp_path / "scripts")
    shutil.copy(ROOT / ".env.example", tmp_path)
    return tmp_path


def _env(folder: Path) -> dict[str, str]:
    script = folder / "scripts" / "env.sh"
    subprocess.run([script], check=True, capture_output=True)  # noqa: S603 - a script of this project
    lines = (folder / ".env").read_text(encoding="utf-8").splitlines()
    return dict(line.split("=", 1) for line in lines)


def test_every_password_is_another_one_and_short_enough_for_flyway(folder: Path) -> None:
    passwords = [value for name, value in _env(folder).items() if name.endswith("_PASSWORD")]
    assert passwords
    assert len(set(passwords)) == len(passwords)
    assert {len(password) for password in passwords} <= set(range(24, 31))


def test_nobody_else_on_the_machine_can_read_the_passwords(folder: Path) -> None:
    _env(folder)
    assert (folder / ".env").stat().st_mode & 0o077 == 0


def test_what_is_in_env_already_stays(folder: Path) -> None:
    (folder / ".env").write_text("ORACLE_PASSWORD=old\nORACLE_PORT=15999\n", encoding="utf-8")
    first = _env(folder)
    assert (first["ORACLE_PASSWORD"], first["ORACLE_PORT"]) == ("old", "15999")
    assert _env(folder) == first


def test_a_port_that_another_program_has_is_left_to_it(folder: Path) -> None:
    """And two names never get the same one, although both want the first that is free."""
    example = folder / ".env.example"
    with socket.create_server(("127.0.0.1", 0)) as other:
        taken = other.getsockname()[1]
        text = re.sub(r"(_PORT)=\d+", rf"\1={taken}", example.read_text(encoding="utf-8"))
        example.write_text(text, encoding="utf-8")
        ports = [int(value) for name, value in _env(folder).items() if name.endswith("_PORT")]
    assert len(ports) > 1
    assert len(set(ports)) == len(ports)
    assert min(ports) > taken


def _databases(folder: Path, *, fails: str = "") -> int:
    """With a docker that only writes down what it is asked, and fails at one of its calls."""
    (folder / "calls").unlink(missing_ok=True)
    path = f"{folder / 'bin'}{os.pathsep}{os.environ['PATH']}"
    script = folder / "scripts" / "databases.sh"
    done = subprocess.run(  # noqa: S603 - a script of this project
        [script], env=os.environ | {"PATH": path, "FAILS": fails}, capture_output=True, check=False
    )
    return done.returncode


def test_databases_fails_when_any_of_its_steps_does(folder: Path) -> None:
    docker = folder / "bin" / "docker"
    docker.parent.mkdir()
    docker.write_text(DOCKER, encoding="utf-8")
    docker.chmod(0o755)
    assert _databases(folder) == 0
    calls = (folder / "calls").read_text(encoding="utf-8").splitlines()
    assert any("migrate" in call for call in calls)
    assert [call for call in calls if _databases(folder, fails=call) == 0] == []
