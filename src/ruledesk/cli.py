"""The commands of `rule-desk`. What a command does lives elsewhere, here is only how to ask."""

from __future__ import annotations

import argparse
import sys
from argparse import Namespace
from collections.abc import Callable, Sequence
from pathlib import Path

import oracledb

from ruledesk import __version__
from ruledesk.core.inspecting import inspect, is_ours
from ruledesk.core.reading import Files
from ruledesk.desk.operating import CommandError
from ruledesk.errors import RuleDeskError
from ruledesk.settings import (
    SettingsError,
)

_EXPECTED = (RuleDeskError, oracledb.Error)
"""Shown as one line. Any other error is a bug and keeps its traceback."""


def main(arguments: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(arguments)
    command: Callable[[Namespace], int] = args.command
    try:
        return command(args)
    except SettingsError as error:
        _print_error(str(error))
        return 2
    except _EXPECTED as error:
        _print_error(str(error) or type(error).__name__)
        return 1


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="rule-desk",
        description="Зміни правил автоматичного проведення: від задачі до нагляду.",
    )
    parser.add_argument("--version", action="version", version=f"rule-desk {__version__}")
    commands = parser.add_subparsers(title="команди", required=True, metavar="команда")

    def add(name: str, command: Callable[[Namespace], int], text: str) -> argparse.ArgumentParser:
        added = commands.add_parser(name, help=text, description=text)
        added.set_defaults(command=command)
        return added

    check = add("check", _check, "перевірити файли правил у теці, без мережі й баз")
    check.add_argument("folder", type=Path, metavar="тека")
    return parser


def _print(text: str) -> None:
    print(text)  # noqa: T201 - this is what the command is for


def _print_error(text: str) -> None:
    print(f"rule-desk: {text}", file=sys.stderr)  # noqa: T201


# --- what a person asks


def _check(args: Namespace) -> int:
    files = _files_in(args.folder)
    found = inspect(files, files)
    for problem in found.problems:
        _print(f"{problem}")
    for remark in found.remarks:
        _print(f"{remark} (зауваження)")
    if not found.problems:
        _print("Помилок немає.")
    return 1 if found.problems else 0


def _files_in(folder: Path) -> Files:
    if not folder.is_dir():
        raise CommandError(f"теки {folder} немає")
    paths = {path.relative_to(folder).as_posix(): path for path in folder.rglob("*")}
    return {
        name: path.read_text(encoding="utf-8", errors="replace")
        for name, path in sorted(paths.items())
        if is_ours(name) and path.is_file()
    }
