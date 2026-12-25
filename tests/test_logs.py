"""The log, one JSON object a line."""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator

import pytest

from ruledesk import logs


@pytest.fixture(autouse=True)
def _as_before() -> Iterator[None]:
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    yield
    root.handlers[:] = handlers
    root.setLevel(level)


def test_a_line_is_one_object_with_its_fields(capsys: pytest.CaptureFixture[str]) -> None:
    logs.set_up("INFO", "json")
    logging.getLogger("ruledesk.x").info(
        "pull request %d: %s", 7, "на тесті\nі ще", extra={"pull_request": 7, "release": None}
    )
    (line,) = capsys.readouterr().err.splitlines()
    logged = json.loads(line)
    assert logged.pop("at").endswith("+00:00")
    assert logged == {
        "level": "info",
        "logger": "ruledesk.x",
        "thread": "MainThread",
        "message": "pull request 7: на тесті\nі ще",
        "pull_request": 7,
        "release": None,
    }


def test_an_error_brings_its_traceback(capsys: pytest.CaptureFixture[str]) -> None:
    logs.set_up("INFO", "json")
    try:
        raise LookupError("nothing there")
    except LookupError:
        logging.getLogger("ruledesk.x").exception("failed")
    logged = json.loads(capsys.readouterr().err)
    assert logged["error"].endswith("LookupError: nothing there")


def test_libraries_do_not_log_every_request(capsys: pytest.CaptureFixture[str]) -> None:
    logs.set_up("DEBUG", "text")
    logging.getLogger("httpx").info("GET https://jira.example")
    logging.getLogger("uvicorn.error").info("Started server process")
    logging.getLogger("uvicorn.error").warning("Exceeded concurrency limit.")
    logging.getLogger("ruledesk").debug("shown")
    logged = capsys.readouterr().err.splitlines()
    assert len(logged) == 1
    assert logged[0].endswith("MainThread: shown")
