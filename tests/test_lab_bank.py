"""The simulated bank on a real Oracle. A forecast in the lab is as good as this history."""

from __future__ import annotations

from collections import Counter
from datetime import date, timedelta

from lab.bank.world import Traffic, clients
from ruledesk.core.model import KYIV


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
