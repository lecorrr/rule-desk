"""`rule-engine`: decides the documents of one bank database, until it is told to stop."""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Sequence
from contextlib import closing

from ruledesk import __version__, logs
from ruledesk.adapters.oracle import Database
from ruledesk.engine.loop import Engine
from ruledesk.engine.store import EngineStore
from ruledesk.serving import HttpServer, ops_app, stop_on_signal
from ruledesk.settings import EngineSettings, SettingsError, load

log = logging.getLogger(__name__)


def main(arguments: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="rule-engine",
        description="Decides the documents of one bank database, until it is told to stop.",
    )
    parser.add_argument("--version", action="version", version=f"rule-engine {__version__}")
    parser.parse_args(arguments)
    try:
        settings = load(EngineSettings)
    except SettingsError as error:
        print(f"rule-engine: {error}", file=sys.stderr)  # noqa: T201 - there is no log yet
        return 2
    logs.set_up(settings.log_level, settings.log_format)
    log.info("rule-engine %s", __version__)
    stop = stop_on_signal()
    with closing(Database(settings.database.login)) as database:
        engine = Engine(EngineStore(database), settings.batch)
        with HttpServer("ops", ops_app(engine.problems), settings.ops_address):
            engine.run(stop)
    return 0
