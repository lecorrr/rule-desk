"""`cases.yaml`: documents whose result people have agreed on.

They say what the rules are for, in a form that a machine can check. A replay shows what a change
does to the documents of last month; a case can be about a document that has never come yet.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Annotated

from pydantic import AfterValidator, BeforeValidator, Field

from ruledesk.core.deciding import Case, Decider, Posted
from ruledesk.core.model import (
    KYIV,
    Action,
    Channel,
    Document,
    Facts,
    Kopiykas,
    RuleSet,
    Slug,
    Strict,
    Title,
    is_iban,
    is_tax_id,
    refuse,
)
from ruledesk.core.reading import Files, Problem, lines_of, read_model

CASES_FILE = "cases.yaml"


def _iban(value: str) -> str:
    if not is_iban(value):
        raise refuse("iban", "це не IBAN: 29 знаків, від UA, з правильними контрольними цифрами")
    return value


def _tax_id(value: str) -> str:
    if not is_tax_id(value):
        raise refuse("tax_id", "код має 8 або 10 цифр")
    return value


def _kyiv_time(value: object) -> datetime:
    try:
        return datetime.strptime(str(value), "%Y-%m-%d %H:%M").replace(tzinfo=KYIV).astimezone(UTC)
    except ValueError as error:
        raise refuse("moment", "час пишіть так: 2026-10-14 11:20, за Києвом") from error


Iban = Annotated[str, AfterValidator(_iban)]
TaxId = Annotated[str, AfterValidator(_tax_id)]
KyivTime = Annotated[datetime, BeforeValidator(_kyiv_time)]


class ExampleDocument(Strict):
    client: TaxId
    payee_iban: Iban
    payee_tax_id: TaxId
    amount: Kopiykas
    purpose: Annotated[str, Field(min_length=1, max_length=420)]
    channel: Channel = Channel.WEB
    submitted: KyivTime


class Known(Strict):
    """What the bank knows when the document comes. Nothing, unless a case says so."""

    payee_paid_days_ago: Annotated[int, Field(ge=0)] | None = None
    same_payment_hours_ago: Annotated[int, Field(ge=0)] | None = None
    posted_today: Kopiykas | None = None
    posted_today_count: Annotated[int, Field(ge=0)] = 0


class Expected(Strict):
    action: Action
    rule: Slug | None = None
    """Say it when the case is about one rule, and leave it out when only the result matters."""


class Example(Strict):
    title: Title
    document: ExampleDocument
    known: Known = Known()
    expect: Expected

    def case(self) -> Case:
        paid, same = self.known.payee_paid_days_ago, self.known.same_payment_hours_ago
        at = self.document.submitted
        return Case(
            Document(
                id=0,
                client_code=self.document.client,
                payee_iban=self.document.payee_iban,
                payee_tax_id=self.document.payee_tax_id,
                amount=self.document.amount,
                purpose=self.document.purpose,
                channel=self.document.channel,
                submitted_at=at,
            ),
            Facts(
                payee_paid_since=None if paid is None else at - timedelta(days=paid),
                same_payment_at=None if same is None else at - timedelta(hours=same),
            ),
        )

    def posted(self) -> Posted:
        return Posted(self.known.posted_today or 0, self.known.posted_today_count)


class Examples(Strict):
    cases: Annotated[tuple[Example, ...], Field(min_length=1, max_length=1000)]


def read_cases(files: Files) -> tuple[Example, ...]:
    return read_model(Examples, files, CASES_FILE).cases


def failed_cases(files: Files, cases: Iterable[Example], rules: RuleSet) -> list[Problem]:
    """Those of `cases`, which were read from `files`, that the rules decide otherwise than
    agreed."""
    decider = Decider(rules)
    failed: list[tuple[int, str]] = []
    for index, example in enumerate(cases):
        decision, expect = decider.decide(example.case(), example.posted()), example.expect
        if decision.action is expect.action and expect.rule in (None, decision.rule_id):
            continue
        wanted = f"{expect.action} ({expect.rule})" if expect.rule else str(expect.action)
        text = f"«{example.title}»: домовлено {wanted}, а виходить {decision.action}"
        failed.append((index, f"{text} ({decision.rule_id})"))
    lines = lines_of(files, CASES_FILE, *(("cases", index) for index, _ in failed))
    return [Problem(CASES_FILE, line, text) for line, (_, text) in zip(lines, failed, strict=True)]
