"""The commands of `rule-desk`. What a command does lives elsewhere, here is only how to ask."""

from __future__ import annotations

import argparse
import logging
import sys
from argparse import Namespace
from collections.abc import Callable, Sequence
from pathlib import Path

import oracledb

from ruledesk import __version__, logs, wiring
from ruledesk.adapters.administration import State
from ruledesk.adapters.terminal import plain, visible
from ruledesk.core import answers, messages
from ruledesk.core.change import BEFORE_MERGE, UNDER_WAY
from ruledesk.core.inspecting import inspect, is_ours
from ruledesk.core.reading import Files
from ruledesk.core.text import Blocks
from ruledesk.desk import operating
from ruledesk.desk.deploying import find_drift
from ruledesk.desk.operating import CommandError
from ruledesk.desk.webhooks import webhooks_app
from ruledesk.errors import RuleDeskError
from ruledesk.ports import RuleStore
from ruledesk.serving import HttpServer, ops_app, stop_on_signal
from ruledesk.settings import (
    DeskSettings,
    ProductionSettings,
    SettingsError,
    SetupSettings,
    load,
)

log = logging.getLogger(__name__)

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

    add("run", _run, "працювати, доки не зупинять")
    add("status", _status, "які правила діють і що в дорозі")
    why = add("why", _why, "чому документ вирішено саме так")
    why.add_argument("document", type=int, metavar="документ")
    why.add_argument("--test", action="store_true", help="документ тестового середовища")
    check = add("check", _check, "перевірити файли правил у теці, без мережі й баз")
    check.add_argument("folder", type=Path, metavar="тека")
    rollback = add("rollback", _roll_back, "повернути правила, що діяли до останнього релізу")
    rollback.add_argument(
        "--why", required=True, metavar="причина", help="наприклад, номер інциденту"
    )
    rollback.add_argument("--yes", action="store_true", help="не перепитувати")
    abort = add("abort", _abort, "зупинити злиту зміну, доки вона не в проді")
    abort.add_argument("pull_request", type=int, metavar="пул-реквест")
    abort.add_argument("--why", required=True, metavar="причина")
    add("bootstrap", _bootstrap, "ввести в дію перші правила там, де їх ще немає")
    setup = add("setup", _setup, "налаштувати Jira й Bitbucket, з ключами адміністратора")
    setup.add_argument("--check", action="store_true", help="лише подивитися, чого бракує")
    return parser


def _print(text: str) -> None:
    print(text)  # noqa: T201 - this is what the command is for


def _print_error(text: str) -> None:
    print(f"rule-desk: {text}", file=sys.stderr)  # noqa: T201


# --- the desk


def _run(_: Namespace) -> int:
    settings = load(DeskSettings)
    logs.set_up(settings.log_level, settings.log_format)
    log.info("rule-desk %s", __version__)
    stop = stop_on_signal()
    secrets = {
        "jira": settings.jira.secret.get_secret_value(),
        "bitbucket": settings.bitbucket.secret.get_secret_value(),
    }
    try:
        with wiring.desk(settings) as (desk, bank):
            operating.require_rules(bank.test, bank.production)
            app = webhooks_app(secrets, desk.wake)
            webhooks = HttpServer("webhooks", app, settings.webhooks_address)

            def problems() -> list[str]:
                not_served = [] if webhooks.is_alive else ["webhooks are not served"]
                return desk.problems() + not_served

            with webhooks, HttpServer("ops", ops_app(problems), settings.ops_address):
                desk.run(stop)
    except _EXPECTED:
        raise
    except Exception:
        log.exception("the desk stops")
        return 1
    return 0


# --- what a person asks


def _status(_: Namespace) -> int:
    settings = load(DeskSettings, allowed=SetupSettings)
    with (
        wiring.environment(settings.test.login) as test,
        wiring.environment(settings.production.login) as production,
        wiring.registry(settings) as registry,
    ):
        drift = find_drift(registry, production)
        warning = () if drift is None else (answers.drift(drift),)
        changes = answers.under_way(registry.changes(BEFORE_MERGE | UNDER_WAY))
        _print(plain((*_rules_in_force(test, production), *warning, *changes)))
    return 0


def _rules_in_force(test: RuleStore, production: RuleStore) -> Blocks:
    return answers.in_force({"прод": production.in_force(), "тест": test.in_force()})


def _why(args: Namespace) -> int:
    if args.test:
        login = load(DeskSettings, allowed=SetupSettings).test.login
    else:
        login = load(ProductionSettings, allowed=SetupSettings).production.login
    with wiring.environment(login) as environment:
        found = environment.decided(args.document)
        if found is None:
            raise CommandError(f"рішення про документ {args.document} немає")
        rules = environment.rules(found.digest)
    origin = f"реліз №{found.release}" if found.release else f"перемикання №{found.past.switch}"
    _print(plain(answers.explain(found.past, found.posted, rules, origin)))
    return 0


def _check(args: Namespace) -> int:
    files = _files_in(args.folder)
    found = inspect(files, files)
    for problem in found.problems:
        _print(visible(f"{problem}"))
    for remark in found.remarks:
        _print(visible(f"{remark} (зауваження)"))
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


# --- what a person does


def _roll_back(args: Namespace) -> int:
    settings = load(ProductionSettings, allowed=SetupSettings)
    with wiring.environment(settings.production.login) as production:
        in_force = operating.release_to_roll_back(production)
        since = messages.moment(in_force.since)
        _print(visible(f"У проді діє реліз №{in_force.release} з {since}: {in_force.reason}"))
        _print(f"До нього діяли правила {str(in_force.previous)[:12]}, їх і буде повернуто.")
        if not args.yes and not _confirmed("Повернути? так / ні: "):
            _print("Нічого не змінено.")
            return 1
        rollout = operating.roll_back(production, in_force, f"вручну: {args.why}")
    _print(f"Повернуто {messages.moment(rollout.since)}.")
    return 0


def _confirmed(question: str) -> bool:
    try:
        return input(question).strip().casefold() == "так"
    except EOFError:  # nobody is at a keyboard
        return False


def _abort(args: Namespace) -> int:
    settings = load(DeskSettings, allowed=SetupSettings)
    with wiring.registry(settings) as registry:
        change = operating.abort(registry, settings.addresses, args.pull_request, args.why)
    _print(visible(f"№{change.pull_request}: {messages.status_line(change)}"))
    return 0


def _bootstrap(_: Namespace) -> int:
    settings = load(DeskSettings, allowed=SetupSettings)
    with (
        wiring.repository(settings) as code,
        wiring.environment(settings.test.login) as test,
        wiring.environment(settings.production.login) as production,
    ):
        operating.bootstrap(code, test, production)
        _print(plain(_rules_in_force(test, production)))
    return 0


def _setup(args: Namespace) -> int:
    settings = load(SetupSettings)
    is_all_there = True
    for finding in wiring.set_up_products(settings, apply=not args.check):
        _print(f"{finding.state.value:<9} {finding.what}")
        is_all_there = is_all_there and finding.state is not State.MISSING
    return 0 if is_all_there else 1
