"""The programs as people start them: real settings, real HTTP, Oracle, and signals.

There is one database for tests, so test and production are the same one here, under two names. A
change that goes through both is played by the lab.
"""

from __future__ import annotations

import subprocess
import sys
from importlib.metadata import version
from pathlib import Path

import pytest
from samples import iban, repository

from ruledesk.cli import main

BIN = Path(sys.executable).parent
LAB_RULES = Path(__file__).parents[1] / "lab" / "rules"


@pytest.mark.parametrize("name", ["rule-desk"])
def test_a_program_knows_its_version(name: str) -> None:
    answer = subprocess.run(  # noqa: S603 - the programs of this project
        [BIN / name, "--version"], capture_output=True, text=True, check=True
    )
    assert answer.stdout == f"{name} {version('rule-desk')}\n"


# --- questions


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
