"""The simulated bank on a real Oracle. A forecast in the lab is as good as this history."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta

import pytest
from bank import Bank

from lab.bank import live
from lab.bank.history import copy_what_is_known, days_until, fill, has_clients
from lab.bank.live import InternetBank
from lab.bank.world import Client, Traffic, clients
from lab.fakes.__main__ import RULES as FOLDER
from ruledesk.core.deciding import Case, Decider, Posted
from ruledesk.core.inspecting import inspect
from ruledesk.core.model import KYIV, Decision, RuleSet
from ruledesk.core.replay import Comparison, compare


def _lab_rules() -> RuleSet:
    paths = FOLDER.rglob("*.yaml")
    files = {path.relative_to(FOLDER).as_posix(): path.read_text("utf-8") for path in paths}
    rules = inspect(files, files).rules
    assert rules is not None
    return rules


RULES = _lab_rules()


@pytest.fixture
def bank(bank: Bank) -> Iterator[Bank]:
    """The history leaves statistics behind, and other tests look at the plans they lead to."""
    bank.start(RULES)
    yield bank
    with bank.admin.transaction() as cursor:
        cursor.execute("BEGIN dbms_stats.delete_schema_stats('BANK'); END;")


def last_days(bank: Bank, how_many: int) -> list[date]:
    return days_until(bank.environment.now().astimezone(KYIV).date(), how_many)


def replayed(bank: Bank, since: date) -> Comparison:
    decider = Decider(RULES)
    until = since + timedelta(days=30)
    return compare(list(bank.environment.history(since, until)), {1: decider}, decider)


def send(bank: Bank, everybody: list[Client], payments: int) -> tuple[InternetBank, list[int]]:
    traffic, internet = Traffic(everybody, "now"), InternetBank(bank.app_login)
    now = datetime.now(UTC)
    return internet, internet.send([one for _ in range(payments) for one in traffic.payment(now)])


def test_a_month_of_payments_looks_like_one() -> None:
    """A quiet weekend, and everybody on a payroll is paid twice."""
    days = [date(2026, 9, 1) + timedelta(days=number) for number in range(30)]
    everybody = clients(days[0], how_many=20)
    traffic = Traffic(everybody)
    month = {day: traffic.day(day, 2_000) for day in days}
    for day, documents in month.items():
        assert {one.submitted_at.astimezone(KYIV).date() for one in documents} == {day}
    busiest_weekend = max(len(month[day]) for day in days if day.weekday() > 4)
    assert busiest_weekend < min(len(month[day]) for day in days if day.weekday() < 5) / 4
    wages = Counter(
        one.payee_iban for documents in month.values() for one in documents if one.channel == "file"
    )
    assert wages == {person.iban: 2 for client in everybody for person in client.staff}


def test_the_history_is_one_that_the_engine_could_have_written(bank: Bank) -> None:
    days = last_days(bank, 3)
    everybody = clients(days[0], how_many=40)
    assert not has_clients(bank.admin)
    written = fill(bank.admin, everybody, Decider(RULES), days, per_day=300)
    assert has_clients(bank.admin)
    found = replayed(bank, days[0])
    assert (found.documents.count, found.unproven) == (written, 0)
    assert written > 500
    statuses = bank.query("SELECT DISTINCT status FROM documents ORDER BY status")
    assert statuses == [("posted",), ("rejected",)], "nobody has left anything lying"

    _, sent = send(bank, everybody, 60)
    engine = bank.engine()
    while engine.run_once():
        pass
    found = replayed(bank, days[0])
    assert (found.documents.count, found.unproven) == (written + len(sent), 0), "it goes on"


class _FailsOnTheSecondDay(Decider):
    left = 400

    def decide(self, case: Case, posted: Posted) -> Decision:
        self.left -= 1
        if self.left < 0:
            raise ConnectionError("the network is gone")
        return super().decide(case, posted)


def test_a_history_is_written_as_a_whole_or_not_at_all(bank: Bank) -> None:
    days = last_days(bank, 3)
    with pytest.raises(ConnectionError):
        fill(bank.admin, clients(days[0], 40), _FailsOnTheSecondDay(RULES), days, per_day=300)
    assert not has_clients(bank.admin)
    assert bank.query("SELECT COUNT(*) FROM documents") == [(0,)]


def test_a_test_environment_knows_the_same_payees(bank: Bank) -> None:
    (yesterday,) = last_days(bank, 1)
    everybody = clients(yesterday, how_many=20)
    copy_what_is_known(bank.admin, everybody)
    known = sum(len({p.iban for p in (*one.suppliers, *one.staff)}) for one in everybody)
    assert bank.query("SELECT COUNT(*) FROM known_payees") == [(known,)]
    assert bank.query("SELECT COUNT(*) FROM documents") == [(0,)]


def test_people_finish_what_the_rules_leave_to_them(
    bank: Bank, monkeypatch: pytest.MonkeyPatch
) -> None:
    (yesterday,) = last_days(bank, 1)
    everybody = clients(yesterday, how_many=20)
    for _ in range(2):  # it can be repeated
        InternetBank(bank.app_login).open_accounts(everybody)
    internet, sent = send(bank, everybody, 60)
    engine = bank.engine()
    while engine.run_once():
        pass
    before = internet.statuses(sent)
    assert before["waiting"] == 0
    assert before["in_review"] > 0
    assert internet.finish() == 0, "a person needs some time"
    monkeypatch.setattr(live, "_PERSON_TAKES_SECONDS", 0.0)
    assert internet.finish() == before["in_review"]
    after = internet.statuses(sent)
    assert (after["in_review"], after.total()) == (0, len(sent))
