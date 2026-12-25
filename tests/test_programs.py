"""The programs as people start them: real settings, real HTTP, Oracle, and signals.

There is one database for tests, so test and production are the same one here, under two names. A
change that goes through both is played by the lab.
"""

from __future__ import annotations

import io
import json
import re
import signal
import subprocess
import sys
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from importlib.metadata import version
from pathlib import Path
from time import monotonic, sleep
from typing import Any

import httpx
import pytest
from bank import Bank, recent
from changes import CHECK, NEW, OLD, RELEASE, change
from samples import iban, repository
from world import ADMIN, AUTHOR, DESK, World, fake_world

from lab.fakes.confluence import HOME
from lab.fakes.web import serve
from ruledesk.adapters.oracle import Login
from ruledesk.adapters.registry import OracleRegistry
from ruledesk.cli import main
from ruledesk.core.change import Stage
from ruledesk.core.model import RuleSet
from ruledesk.desk.service import Desk
from ruledesk.engine_program import main as engine_main

BIN = Path(sys.executable).parent
LAB_RULES = Path(__file__).parents[1] / "lab" / "rules"
SECRET = "s" * 32


@pytest.fixture
def world() -> Iterator[World]:
    found = fake_world(repository())
    yield found
    found.close()


@pytest.fixture
def desk(
    monkeypatch: pytest.MonkeyPatch,
    logins: Mapping[str, Login],
    bank: Bank,
    registry: OracleRegistry,
    world: World,
) -> Iterator[pytest.MonkeyPatch]:
    """The settings of a desk whose products answer over HTTP."""
    assert world.fakes is not None
    servers = [serve(fake, "127.0.0.1", 0) for fake in world.fakes]
    jira, bitbucket, confluence = (f"http://127.0.0.1:{one.server_port}" for one in servers)
    login, own = logins["desk"], logins["registry"]
    token = world.tokens[DESK]
    variables = {
        "PRODUCTION_DSN": login.dsn,
        "PRODUCTION_PASSWORD": login.password,
        "TEST_DSN": login.dsn.replace("127.0.0.1", "localhost"),
        "TEST_PASSWORD": login.password,
        "REGISTRY_DSN": own.dsn,
        "REGISTRY_PASSWORD": own.password,
        "JIRA_URL": jira,
        "JIRA_TOKEN": token,
        "JIRA_SECRET": SECRET,
        "JIRA_PROJECT": "RULE",
        "JIRA_STATUSES": json.dumps({"approval": "Чекає погодження", "approved": "Погоджено"}),
        "BITBUCKET_URL": bitbucket,
        "BITBUCKET_TOKEN": token,
        "BITBUCKET_SECRET": SECRET,
        "BITBUCKET_PROJECT": "RULES",
        "BITBUCKET_REPOSITORY": "posting",
        "CONFLUENCE_URL": confluence,
        "CONFLUENCE_TOKEN": token,
        "CONFLUENCE_SPACE": "RULES",
        "CONFLUENCE_HOME_PAGE": HOME,
        "WEBHOOKS_ADDRESS": "127.0.0.1:0",
        "OPS_ADDRESS": "127.0.0.1:0",
        "POLL_SECONDS": "5",
    }
    for name, value in variables.items():
        monkeypatch.setenv(f"RULE_DESK_{name}", value)
    yield monkeypatch
    for server in servers:
        server.shutdown()
        server.server_close()


def until[T](look: Callable[[], T | None], seconds: float = 20) -> T:
    end = monotonic() + seconds
    while monotonic() < end:
        if found := look():
            return found
        sleep(0.05)
    raise TimeoutError(f"nothing within {seconds} s")


class Program:
    def __init__(self, process: subprocess.Popen[bytes], output: Path) -> None:
        self.process = process
        self._output = output

    def log(self) -> list[dict[str, Any]]:
        lines = self._output.read_text(encoding="utf-8").splitlines(keepends=True)
        return [json.loads(line) for line in lines if line.endswith("\n")]

    def address(self, name: str) -> str:
        """Where it listens. It logs that itself, because the system chose the port."""

        def look() -> str | None:
            lines = (re.search(rf"^{name} at (http://\S+)", one["message"]) for one in self.log())
            return next((found[1] for found in lines if found), None)

        return until(look)

    def stop(self) -> int:
        self.process.send_signal(signal.SIGTERM)
        return self.process.wait(20)


@contextmanager
def started(folder: Path, *command: str) -> Iterator[Program]:
    output = folder / "log"
    with output.open("wb") as log:
        process = subprocess.Popen(  # noqa: S603 - the programs of this project
            [BIN / command[0], *command[1:]], stdout=log, stderr=log
        )
    try:
        yield Program(process, output)
    finally:
        process.kill()
        process.wait()


@pytest.mark.parametrize("name", ["rule-desk", "rule-engine"])
def test_a_program_knows_its_version(name: str) -> None:
    answer = subprocess.run(  # noqa: S603 - the programs of this project
        [BIN / name, "--version"], capture_output=True, text=True, check=True
    )
    assert answer.stdout == f"{name} {version('rule-desk')}\n"


# --- the programs that run on and on


def test_the_engine_decides_until_a_signal_stops_it(
    bank: Bank, logins: Mapping[str, Login], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("RULE_ENGINE_DATABASE_DSN", logins["engine"].dsn)
    monkeypatch.setenv("RULE_ENGINE_DATABASE_PASSWORD", logins["engine"].password)
    monkeypatch.setenv("RULE_ENGINE_OPS_ADDRESS", "127.0.0.1:0")
    bank.start(NEW)
    with started(tmp_path, "rule-engine") as engine:
        (number,) = bank.send([recent(bank.environment)])
        until(lambda: bank.environment.decided(number))
        ops = engine.address("ops")
        assert httpx.get(f"{ops}/healthz").json() == {"problems": []}
        assert 'rule_engine_decisions_total{action="post"} 1.0' in httpx.get(f"{ops}/metrics").text
        assert engine.log()[0]["message"] == f"rule-engine {version('rule-desk')}"
        assert engine.stop() == 0


def test_the_desk_works_until_a_signal_stops_it(
    desk: pytest.MonkeyPatch, bank: Bank, world: World, tmp_path: Path
) -> None:
    assert main(["bootstrap"]) == 0
    desk.setenv("RULE_DESK_ADMIN_JIRA_TOKEN", world.tokens[ADMIN])
    author = world.person(AUTHOR)
    with started(tmp_path, "rule-desk", "run") as refused:
        assert refused.process.wait(20) == 2, "it started with the token of an administrator"
    desk.delenv("RULE_DESK_ADMIN_JIRA_TOKEN")
    with started(tmp_path, "rule-desk", "run") as running:
        issue = author.open_issue("Підняти ліміт")
        number = author.propose(
            f"{issue} Підняти ліміт", "more", repository("2 000.00") | {"cases.yaml": "cases: 1\n"}
        )
        comments = until(lambda: author.comments_in(number))
        assert "Перевірка знайшла помилки" in comments[0]
        ops = running.address("ops")
        assert httpx.get(f"{ops}/healthz").json() == {"problems": []}
        assert httpx.post(f"{running.address('webhooks')}/webhooks/jira").status_code == 401
        assert running.log()[0]["message"] == f"rule-desk {version('rule-desk')}"
        assert running.stop() == 0
        assert {line["level"] for line in running.log()} == {"info"}


def test_a_desk_without_rules_says_what_comes_first(
    desk: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["run"]) == 1
    assert "rule-desk bootstrap" in capsys.readouterr().err


# --- setting up


def test_setup_adds_what_is_missing_and_lists_it(
    desk: pytest.MonkeyPatch, world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    for name, value in {
        "WEBHOOKS_URL": "http://127.0.0.1:8700",
        "ADMIN_JIRA_TOKEN": world.tokens[ADMIN],
        "ADMIN_BITBUCKET_TOKEN": world.tokens[ADMIN],
    }.items():
        desk.setenv(f"RULE_DESK_{name}", value)

    def states() -> set[str]:
        return {line.split()[0] for line in capsys.readouterr().out.splitlines()}

    assert (main(["setup", "--check"]), states()) == (1, {"бракує", "є"})
    assert (main(["setup"]), states()) == (0, {"зроблено", "є"})
    assert (main(["setup", "--check"]), states()) == (0, {"є"})


def test_bootstrap_can_be_repeated_and_overwrites_nothing(
    desk: pytest.MonkeyPatch, bank: Bank, world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["bootstrap"]) == 0
    in_force = bank.environment.in_force()
    assert in_force is not None
    assert (in_force.switch, in_force.reason) == (1, "перші правила")
    world.person(AUTHOR).commit("main", {"rules.yaml": "rules: []\n"}, "Зіпсовано")
    assert main(["bootstrap"]) == 0
    assert capsys.readouterr().out.count(in_force.digest[:12]) == 4, "twice, for test and for prod"
    assert bank.environment.in_force() == in_force


# --- questions


def test_status_shows_the_rules_in_force_and_the_changes_under_way(
    desk: pytest.MonkeyPatch,
    bank: Bank,
    registry: OracleRegistry,
    capsys: pytest.CaptureFixture[str],
) -> None:
    bank.start(OLD)
    registry.save(change(Stage.TEST), "щось", None)
    assert main(["status"]) == 0
    output = capsys.readouterr().out
    assert OLD.digest[:12] in output
    assert "RULE-7 Підняти ліміт" in output


def test_status_says_what_to_do_about_rules_that_came_past_the_desk(
    desk: pytest.MonkeyPatch,
    bank: Bank,
    registry: OracleRegistry,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def warns() -> bool:
        assert main(["status"]) == 0
        return "в обхід" in capsys.readouterr().out

    assert not warns(), "there are no rules at all"
    bank.start(OLD)
    assert not warns()
    bank.environment.roll_out(99, NEW, OLD.digest, "хтось уночі")
    assert warns()
    assert main(["rollback", "--why", "INC-4", "--yes"]) == 0
    assert not warns()


def test_why_explains_a_decision(
    desk: pytest.MonkeyPatch, bank: Bank, capsys: pytest.CaptureFixture[str]
) -> None:
    bank.start(NEW)
    ids = bank.send([recent(bank.environment), recent(bank.environment, amount=600_000)])
    assert main(["why", str(ids[0])]) == 1
    assert f"рішення про документ {ids[0]} немає" in capsys.readouterr().err
    bank.engine().run_once()
    assert main(["why", str(ids[0])]) == 0
    assert "Правило small" in capsys.readouterr().out
    assert main(["why", str(ids[1]), "--test"]) == 0
    assert "Дивиться людина" in capsys.readouterr().out


def test_check_needs_nothing_but_the_files(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for name, content in repository().items():
        (tmp_path / name).write_text(content, encoding="utf-8")
    assert main(["check", str(tmp_path)]) == 0
    assert capsys.readouterr().out == "Помилок немає.\n"
    (tmp_path / "lists").mkdir(exist_ok=True)
    unused = "kind: tax_id\ntitle: Свої\nentries: []\n"
    (tmp_path / "lists" / "staff.yaml").write_text(unused, encoding="utf-8")
    assert main(["check", str(tmp_path)]) == 0
    remark, verdict = capsys.readouterr().out.splitlines()
    assert remark.startswith("lists/staff.yaml:")
    assert (remark.endswith(" (зауваження)"), verdict) == (True, "Помилок немає.")
    wrong = repository()["cases.yaml"].replace(iban(1), iban(1)[:-1] + "7")
    (tmp_path / "cases.yaml").write_text(wrong, encoding="utf-8")
    (tmp_path / "rules.yaml").write_text("rules: [", encoding="utf-8")
    assert main(["check", str(tmp_path)]) == 1
    problems = capsys.readouterr().out.splitlines()
    assert [line.split(":")[0] for line in problems] == ["cases.yaml", "rules.yaml"]
    assert main(["check", str(tmp_path / "nowhere")]) == 1
    assert "nowhere немає" in capsys.readouterr().err


def test_the_rules_of_the_lab_are_in_order(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["check", str(LAB_RULES)]) == 0
    assert capsys.readouterr().out == "Помилок немає.\n"


# --- what a person does


def release(bank: Bank, rules: RuleSet = NEW) -> None:
    bank.start(OLD)
    bank.environment.roll_out(12, rules, OLD.digest, "RULE-7 Підняти ліміт")


@pytest.mark.parametrize(("answer", "code", "digest"), [("Так ", 0, OLD), ("", 1, NEW)])
def test_rollback_asks_first(
    desk: pytest.MonkeyPatch, bank: Bank, answer: str, code: int, digest: RuleSet
) -> None:
    release(bank)
    desk.setattr("builtins.input", lambda _: answer)
    assert main(["rollback", "--why", "INC-3"]) == code
    in_force = bank.environment.in_force()
    assert in_force is not None
    assert in_force.digest == digest.digest


def test_rollback_without_a_keyboard_changes_nothing(
    desk: pytest.MonkeyPatch, bank: Bank, capsys: pytest.CaptureFixture[str]
) -> None:
    release(bank)
    desk.setattr("sys.stdin", io.StringIO())
    assert main(["rollback", "--why", "INC-3"]) == 1
    assert "Нічого не змінено" in capsys.readouterr().out
    in_force = bank.environment.in_force()
    assert in_force is not None
    assert in_force.digest == NEW.digest


def test_rollback_needs_the_bank_and_nothing_else(
    desk: pytest.MonkeyPatch, bank: Bank, capsys: pytest.CaptureFixture[str]
) -> None:
    release(bank)
    for name in ("REGISTRY_DSN", "JIRA_URL", "BITBUCKET_TOKEN", "CONFLUENCE_SPACE"):
        desk.delenv(f"RULE_DESK_{name}")
    assert main(["rollback", "--why", "INC-3", "--yes"]) == 0
    assert "реліз №12" in capsys.readouterr().out
    in_force = bank.environment.in_force()
    assert in_force is not None
    assert (in_force.digest, in_force.reason) == (OLD.digest, "вручну: INC-3")
    assert main(["rollback", "--why", "INC-3", "--yes"]) == 1
    assert "реліз 12 уже повернуто: вручну: INC-3" in capsys.readouterr().err


def test_a_merged_change_can_be_aborted(
    desk: pytest.MonkeyPatch, registry: OracleRegistry, capsys: pytest.CaptureFixture[str]
) -> None:
    waiting = RELEASE.model_copy(update={"production": None})
    registry.save(change(Stage.SCHEDULED, release=waiting, check=CHECK), "щось", None)
    assert main(["abort", "7", "--why", "передумали"]) == 0
    assert "зупинено вручну: передумали" in capsys.readouterr().out
    found = registry.change(7)
    assert found is not None
    assert found.stage is Stage.ABORTED
    assert main(["abort", "7", "--why", "ще раз"]) == 1
    assert main(["abort", "8", "--why", "щось"]) == 1
    assert "пул-реквесту №8 у журналі немає" in capsys.readouterr().err


# --- when something is wrong


def test_the_engine_names_a_setting_that_is_missing(capsys: pytest.CaptureFixture[str]) -> None:
    assert engine_main([]) == 2
    assert "rule-engine: RULE_ENGINE_DATABASE: Field required" in capsys.readouterr().err


def test_a_desk_that_fails_logs_why_and_ends(
    desk: pytest.MonkeyPatch, bank: Bank, capsys: pytest.CaptureFixture[str]
) -> None:
    """Whoever started it starts it again."""
    bank.start(NEW)

    def fail(*_: object) -> None:
        raise ZeroDivisionError("a bug")

    desk.setattr(Desk, "run", fail)
    assert main(["run"]) == 1
    last = json.loads("".join(capsys.readouterr()).splitlines()[-1])
    assert (last["level"], last["message"]) == ("error", "the desk stops")
    assert "ZeroDivisionError: a bug" in str(last)


def test_wrong_settings_are_named_all_at_once(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["status"]) == 2
    error = capsys.readouterr().err
    assert error.startswith("rule-desk: RULE_DESK_PRODUCTION: ")
    assert "RULE_DESK_JIRA: " in error


def test_a_database_that_is_out_of_reach_is_no_bug(
    desk: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    desk.setenv("RULE_DESK_PRODUCTION_DSN", "127.0.0.1:1/NOWHERE")
    assert main(["rollback", "--why", "INC-3", "--yes"]) == 1
    error = capsys.readouterr().err
    assert error.startswith("rule-desk: ")
    assert "Traceback" not in error


def test_an_unexpected_error_keeps_its_traceback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def broken(*_: object) -> None:
        raise KeyError("a bug")

    monkeypatch.setattr("ruledesk.cli.inspect", broken)
    with pytest.raises(KeyError, match="a bug"):
        main(["check", str(tmp_path)])
