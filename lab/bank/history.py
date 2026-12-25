"""A month in which the engine has decided already.

A bank that starts to use the desk has such a month. Here it is made up, but not the decisions: each
document goes through the same function that the engine calls. Only the clock is another one.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from itertools import batched
from random import Random

import oracledb

from lab.bank.world import Client, Traffic
from ruledesk.adapters.oracle import Database
from ruledesk.core.deciding import Decider, Posted
from ruledesk.core.model import Action, Document, Facts
from ruledesk.engine.batch import Decided, Waiting, Work, decide

_ENGINE_TAKES = timedelta(seconds=1)
_PERSON_TAKES = timedelta(minutes=20)
_ROWS_AT_ONCE = 5_000


@dataclass(slots=True)
class _Account:
    """What the bank knows about one client while the month goes by."""

    known: dict[str, datetime]
    decided: int = 0
    sent: dict[tuple[str, int], datetime] = field(default_factory=dict)
    posted: dict[date, Posted] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Done:
    """A document of the past with its decision, and what became of it."""

    document: Document
    decided: Decided
    status: str
    decided_at: datetime


class Month:
    """Lets the days go by, one after another."""

    def __init__(self, clients: Sequence[Client], decider: Decider, switch: int = 1) -> None:
        self._clients = clients
        self._decider = decider
        self._switch = switch
        self._people = Random("operators")  # noqa: S311 - it has to be repeatable, not secret
        self._accounts = {client.code: _Account(_paid_before(client)) for client in clients}

    def day(self, documents: Iterable[Document]) -> Iterator[Done]:
        for document in documents:
            account = self._accounts[document.client_code]
            at = document.submitted_at + _ENGINE_TAKES
            since, payment = account.known.get(document.payee_iban), _payment(document)
            facts = Facts(
                payee_paid_since=since if since is not None and since <= at else None,
                same_payment_at=account.sent.get(payment),
            )
            work = Work(
                client_code=document.client_code,
                decided=account.decided,
                switch=self._switch,
                digest="",
                now=at,
                waiting=[Waiting(document, facts)],
                posted=account.posted,
            )
            outcome = decide(work, self._decider)
            (decided,) = outcome.decisions
            account.decided += 1
            account.sent[payment] = document.submitted_at
            account.posted |= outcome.posted
            status = self._status(decided.decision.action)
            if status == "posted":
                person = _PERSON_TAKES if decided.decision.action is Action.REVIEW else timedelta(0)
                account.known.setdefault(document.payee_iban, at + person)
            yield Done(document, decided, status, at)

    def _status(self, action: Action) -> str:
        """Nobody leaves a document lying: a person has looked at everything that was theirs."""
        if action is Action.REVIEW:
            return "posted" if self._people.random() < 0.94 else "rejected"
        return "posted" if action is Action.POST else "rejected"

    # --- what is left of it in the end

    def clients(self) -> list[tuple[str, str, int]]:
        return [(one.code, one.name, self._accounts[one.code].decided) for one in self._clients]

    def client_days(self) -> list[tuple[str, date, int, int]]:
        return [
            (code, day, posted.total, posted.count)
            for code, account in self._accounts.items()
            for day, posted in account.posted.items()
        ]

    def known_payees(self) -> list[tuple[str, str, datetime]]:
        return [
            (code, payee, since)
            for code, account in self._accounts.items()
            for payee, since in account.known.items()
        ]


def _paid_before(client: Client) -> dict[str, datetime]:
    payees = (*client.suppliers, *client.staff)
    return {payee.iban: payee.paid_since for payee in payees if payee.paid_since is not None}


def _payment(document: Document) -> tuple[str, int]:
    return document.payee_iban, document.amount


# --- into the database


def has_clients(admin: Database) -> bool:
    with admin.transaction() as cursor:
        cursor.execute("SELECT COUNT(*) FROM clients WHERE ROWNUM = 1")
        return bool(cursor.fetchone()[0])


def fill(
    admin: Database, clients: Sequence[Client], decider: Decider, days: Sequence[date], per_day: int
) -> int:
    """Writes the month past the rights that the users of the bank have, so it takes the
    administrator. The rules must be in force already. Returns the number of documents.

    Everything or nothing: half a history would be worse than none.
    """
    month, traffic, written = Month(clients, decider), Traffic(clients), 0
    with admin.transaction() as cursor:
        # Everything else refers to the clients, so they come first. They are counted at the end.
        accounts = [(code, name) for code, name, _ in month.clients()]
        _write(cursor, "INSERT INTO clients (code, name) VALUES (:1, :2)", accounts)
        for day in days:
            for some in batched(month.day(traffic.day(day, per_day)), _ROWS_AT_ONCE, strict=False):
                _write_decided(cursor, some)
                written += len(some)
        counts = [(decided, code) for code, _, decided in month.clients()]
        _write(cursor, "UPDATE clients SET decided = :1 WHERE code = :2", counts)
        _write(cursor, "INSERT INTO client_days VALUES (:1, :2, :3, :4)", month.client_days())
        _write(cursor, "INSERT INTO known_payees VALUES (:1, :2, :3)", month.known_payees())
        # The first rules were there when the month began.
        cursor.execute(
            "UPDATE rule_switches SET switched_at = CAST(:first AS TIMESTAMP) WHERE no = 1",
            first=days[0],
        )
    with admin.transaction() as cursor:
        # A bank does this every night. The database plans its queries by it.
        cursor.execute("BEGIN dbms_stats.gather_schema_stats('BANK', cascade => TRUE); END;")
    return written


def copy_what_is_known(admin: Database, clients: Sequence[Client]) -> None:
    """The clients and the payees they know, for a test environment. In a bank it would be a copy of
    production."""
    accounts = [(one.code, one.name) for one in clients]
    payees = [
        (one.code, iban, since) for one in clients for iban, since in _paid_before(one).items()
    ]
    with admin.transaction() as cursor:
        _write(cursor, "INSERT INTO clients (code, name) VALUES (:1, :2)", accounts)
        _write(cursor, "INSERT INTO known_payees VALUES (:1, :2, :3)", payees)


def _write(cursor: oracledb.Cursor, statement: str, rows: Iterable[tuple[object, ...]]) -> None:
    for some in batched(rows, _ROWS_AT_ONCE, strict=False):
        cursor.executemany(statement, list(some))


def _write_decided(cursor: oracledb.Cursor, done: Sequence[Done]) -> None:
    cursor.executemany(
        """
        INSERT INTO decisions
            (document_id, client_code, client_no, kyiv_day, switch_no, action, rule_id,
             payee_paid_since, same_payment_at, decided_at)
        VALUES (:1, :2, :3, :4, 1, :5, :6, :7, :8, :9)
        """,
        [
            (
                number,
                one.document.client_code,
                one.decided.client_no,
                one.decided.day,
                one.decided.decision.action.value,
                one.decided.decision.rule_id,
                one.decided.facts.payee_paid_since,
                one.decided.facts.same_payment_at,
                one.decided_at,
            )
            for number, one in zip(_write_documents(cursor, done), done, strict=True)
        ],
    )


def _write_documents(cursor: oracledb.Cursor, done: Sequence[Done]) -> list[int]:
    ids = cursor.var(int, arraysize=len(done))
    cursor.setinputsizes(*[None] * 8, ids)
    cursor.executemany(
        """
        INSERT INTO documents
            (client_code, payee_iban, payee_tax_id, amount, purpose, channel, submitted_at, status)
        VALUES (:1, :2, :3, :4, :5, :6, :7, :8)
        RETURNING id INTO :9
        """,
        [
            (
                one.document.client_code,
                one.document.payee_iban,
                one.document.payee_tax_id,
                one.document.amount,
                one.document.purpose,
                one.document.channel,
                one.document.submitted_at,
                one.status,
            )
            for one in done
        ],
    )
    return [ids.getvalue(row)[0] for row in range(len(done))]


def days_until(last: date, how_many: int) -> list[date]:
    """So many days in a row. The last one is the day before `last`."""
    return [last - timedelta(days=back) for back in range(how_many, 0, -1)]
