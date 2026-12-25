"""The load test itself, on a few documents, so that it still works when somebody needs it."""

import pytest
from bank import Bank

from lab import load


def test_a_small_load(bank: Bank, capsys: pytest.CaptureFixture[str]) -> None:
    assert load.main(["--documents", "300", "--engines", "2"]) == 0
    speed, trouble = capsys.readouterr().out.splitlines()
    assert speed.startswith("2 engines: ")
    assert "every document decided once" in trouble
    assert bank.query("SELECT COUNT(*) FROM documents") == [(0,)]


def test_a_decision_that_is_missing_is_noticed(bank: Bank, monkeypatch: pytest.MonkeyPatch) -> None:
    send = load.Bench.send
    monkeypatch.setattr(load.Bench, "send", lambda self, how_many: send(self, how_many - 1))
    with pytest.raises(load.LoadError, match="299 decisions for 300 documents"):
        load.main(["--documents", "300", "--engines", "1"])
