"""One line of JSON for each event, so that whoever collects the logs can search them by field."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import Literal

_ALWAYS_THERE = frozenset(vars(logging.makeLogRecord({}))) | {"message", "asctime", "taskName"}


class JsonLines(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        fields: dict[str, object] = {
            "at": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname.lower(),
            "logger": record.name,
            "thread": record.threadName,
            "message": record.getMessage(),
        }
        fields |= {name: value for name, value in vars(record).items() if name not in _ALWAYS_THERE}
        if record.exc_info:
            fields["error"] = self.formatException(record.exc_info)
        return json.dumps(fields, ensure_ascii=False, default=str)


def set_up(level: str, style: Literal["json", "text"]) -> None:
    handler = logging.StreamHandler()
    if style == "json":
        handler.setFormatter(JsonLines())
    else:
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)-7s %(threadName)s: %(message)s")
        )
    logging.basicConfig(level=level, handlers=[handler], force=True)
    # Every request, at INFO. Uvicorn also warns of each one that it refuses, and whoever sends many
    # of those would push everything else out of the log.
    for talkative, least in (
        ("httpx", logging.WARNING),
        ("httpcore", logging.WARNING),
        ("uvicorn", logging.ERROR),
    ):
        logging.getLogger(talkative).setLevel(max(least, logging.getLogger().level))
