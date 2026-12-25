"""`python -m lab.bank history` writes a month of the past, `python -m lab.bank live` goes on from
there until it is stopped."""

from __future__ import annotations

import argparse
import logging
import sys
from contextlib import closing
from datetime import UTC, datetime
from time import perf_counter
from typing import Annotated

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from lab.bank.history import copy_what_is_known, days_until, fill, has_clients
from lab.bank.live import InternetBank, work
from lab.bank.world import Traffic, clients
from ruledesk import logs
from ruledesk.adapters.environment import OracleEnvironment
from ruledesk.adapters.oracle import Database, Login
from ruledesk.core.deciding import Decider
from ruledesk.core.model import KYIV
from ruledesk.serving import stop_on_signal

log = logging.getLogger("lab.bank")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="LAB_", frozen=True, hide_input_in_errors=True)

    production_dsn: str = "127.0.0.1:15210/PRODUCTION"
    test_dsn: str = "127.0.0.1:15210/TEST"
    bank_app_password: SecretStr = SecretStr("")
    oracle_password: SecretStr = SecretStr("")
    """Of the administrator. Only the history needs it."""
    history_days: Annotated[int, Field(ge=1, le=92)] = 30
    documents_per_day: Annotated[int, Field(ge=1)] = 6_000
    documents_per_minute: Annotated[float, Field(ge=0)] = 60


def _history(settings: Settings) -> int:
    days = days_until(datetime.now(UTC).astimezone(KYIV).date(), settings.history_days)
    everybody = clients(days[0])
    password = settings.oracle_password.get_secret_value()
    with (
        closing(Database(Login(settings.production_dsn, "system", password, "BANK"))) as production,
        closing(Database(Login(settings.test_dsn, "system", password, "BANK"))) as test,
    ):
        if has_clients(production):
            log.info("the history is there already")
        else:
            environment = OracleEnvironment(production)
            in_force = environment.in_force()
            if in_force is None:
                log.error("the history needs rules: `rule-desk bootstrap`, and then this")
                return 1
            decider, began = Decider(environment.rules(in_force.digest)), perf_counter()
            written = fill(production, everybody, decider, days, settings.documents_per_day)
            took = perf_counter() - began
            log.info("%d documents of %d days in %.0f s", written, len(days), took)
        if not has_clients(test):
            copy_what_is_known(test, everybody)
    return 0


def _live(settings: Settings) -> int:
    stop = stop_on_signal()
    password = settings.bank_app_password.get_secret_value()
    everybody = clients(datetime.now(UTC).date())
    with (
        closing(Database(Login(settings.production_dsn, "bank_app", password, "BANK"))) as first,
        closing(Database(Login(settings.test_dsn, "bank_app", password, "BANK"))) as second,
    ):
        banks = [InternetBank(first), InternetBank(second)]
        for bank in banks:
            bank.open_accounts(everybody)
        log.info("%g documents a minute", settings.documents_per_minute)
        traffic = Traffic(everybody, seed=datetime.now(UTC))
        work(banks, traffic, settings.documents_per_minute, stop)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m lab.bank", description=__doc__)
    commands = {"history": _history, "live": _live}
    parser.add_argument("command", choices=commands)
    command = commands[parser.parse_args().command]
    logs.set_up("INFO", "text")
    return command(Settings())


if __name__ == "__main__":
    sys.exit(main())
