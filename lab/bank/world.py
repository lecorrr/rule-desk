"""The clients of the bank, whom they pay, and their payments.

Nobody here is real: every bank code in an account number starts with 00000, every tax code with 99.
The same seed gives the same bank and the same month.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from enum import Enum, auto
from random import Random

from ruledesk.core.model import KYIV, Document

_WORDS = (
    *("Обрій", "Джерело", "Смерека", "Вербиця", "Млин", "Кузня", "Затишок", "Світанок"),
    *("Калина", "Крок", "Вітрило", "Маяк", "Пасіка", "Горіх", "Криниця", "Ластівка"),
)
_GOODS = (
    *("оренду приміщення", "папір", "меблі", "пальне", "ремонт автомобіля", "рекламні послуги"),
    *("бухгалтерські послуги", "комплектуючі", "продукти харчування", "будівельні матеріали"),
    *("перевезення вантажу", "охорону", "програмне забезпечення", "пакування", "прибирання"),
)
_TAXES = ("ПДВ", "єдиного податку", "ЄСВ", "податку на прибуток", "ПДФО")
_MONTHS = (
    *("січень", "лютий", "березень", "квітень", "травень", "червень"),
    *("липень", "серпень", "вересень", "жовтень", "листопад", "грудень"),
)
_BY_HOUR = (0, 0, 0, 0, 0, 0, 0, 1, 4, 9, 13, 13, 9, 8, 10, 12, 10, 6, 3, 1, 1, 0.5, 0.2, 0.1)
"""How the payments of a day are spread over its hours in Kyiv."""
_BY_WEEKDAY = (1.15, 1.05, 1.0, 1.0, 1.1, 0.12, 0.06)
_FILES_SHARE = 0.2
"""How many of the documents of a working day may come in payroll files."""


class _Kind(Enum):
    """What a client pays for."""

    TAX = auto()
    SUPPLIER = auto()
    SUPPLIER_TWICE = auto()
    """The same payment two times, by mistake."""
    LOAN = auto()
    STRANGER = auto()
    """Somebody whom the client has never paid before."""
    STOP_LIST = auto()


_SHARES = {
    _Kind.TAX: 0.12,
    _Kind.SUPPLIER: 0.71,
    _Kind.SUPPLIER_TWICE: 0.01,
    _Kind.LOAN: 0.02,
    _Kind.STRANGER: 0.1399,
    _Kind.STOP_LIST: 0.0001,
}


def iban(bank: int, account: int) -> str:
    """An account number with the right check digits."""
    rest = f"{bank:06d}{account:019d}"
    return f"UA{98 - int(rest + '301000') % 97:02d}{rest}"


@dataclass(frozen=True, slots=True)
class Payee:
    iban: str
    tax_id: str
    usual_amount: int
    paid_since: datetime | None = None
    """When this client paid them for the first time, if that was before the history begins."""


TREASURY = tuple(Payee(iban(0, one), f"9900000{one}", 30_000_00) for one in (1, 2, 3))
STOP_LIST = tuple(Payee(iban(0, one), f"99000{one}", 5_000_00) for one in (666, 667))
"""The same tax codes stand in the lists of the rules repository."""


@dataclass(frozen=True, slots=True)
class Client:
    code: str
    name: str
    channel: str
    weight: float
    """How much more than others this client pays."""
    suppliers: tuple[Payee, ...]
    staff: tuple[Payee, ...]
    payday: int
    """The day of the month with the wages. The advance comes two weeks later."""


def clients(opened: date, how_many: int = 300, seed: int = 1) -> list[Client]:
    """The bank's clients. `opened` is the first day of the history: whoever they knew by then,
    they paid for the first time before it."""
    dice = Random(seed)  # noqa: S311 - it has to be repeatable, not secret
    return [_client(number, opened, dice) for number in range(1, how_many + 1)]


def _client(number: int, opened: date, dice: Random) -> Client:
    def known(payee: Payee) -> Payee:
        at = datetime.combine(opened, time(12), UTC) - timedelta(days=dice.randrange(1, 900))
        return replace(payee, paid_since=at)

    staff = dice.randrange(8, 120) if dice.random() < 0.4 else 0
    return Client(
        code=f"99{100_000 + number}",
        name=f"ТОВ «{_WORDS[number % len(_WORDS)]}-{number}»",
        channel="api" if dice.random() < 0.3 else "web",
        weight=min(dice.paretovariate(1.3), 20),
        suppliers=tuple(known(company(dice, 20_000_00, 1.1)) for _ in range(dice.randrange(4, 25))),
        staff=tuple(known(_person(dice)) for _ in range(staff)),
        payday=dice.randrange(1, 15),
    )


def company(dice: Random, usual: int, spread: float) -> Payee:
    account = dice.randrange(1_000, 10**12)
    amount = _whole(usual * dice.lognormvariate(0, spread))
    code = f"99{dice.randrange(200_000, 900_000)}"
    return Payee(iban(dice.randrange(1, 10), account), code, amount)


def _person(dice: Random) -> Payee:
    account = dice.randrange(1_000, 10**12)
    amount = _whole(14_000_00 * dice.lognormvariate(0, 0.4))
    return Payee(iban(dice.randrange(1, 10), account), f"9999{dice.randrange(10**6):06d}", amount)


class Traffic:
    """What the clients send."""

    def __init__(self, senders: Sequence[Client], seed: object = 1) -> None:
        self._dice = Random(f"traffic {seed}")  # noqa: S311
        self._clients = senders
        self._weights = [client.weight for client in senders]

    def day(self, day: date, per_day: int) -> list[Document]:
        """The payments of one day, in the order in which they come."""
        singles: list[Document] = []
        wanted = round(per_day * (1 - _FILES_SHARE) * _BY_WEEKDAY[day.weekday()])
        while len(singles) < wanted:
            singles += self.payment(self._moment(day))
        files = self._files(day, round(per_day * _FILES_SHARE))
        return sorted([*singles, *files], key=lambda document: document.submitted_at)

    def _files(self, day: date, most: int) -> Iterator[Document]:
        for client in self._clients:
            if most > 0 and _pays_wages(client, day):
                yield from self.payroll(client, self._moment(day))
                most -= len(client.staff)

    def _moment(self, day: date) -> datetime:
        (hour,) = self._dice.choices(range(24), _BY_HOUR)
        at = datetime.combine(day, time(hour), KYIV)
        return at.astimezone(UTC) + timedelta(milliseconds=self._dice.randrange(3_600_000))

    def payment(self, at: datetime) -> list[Document]:
        """What a client does at one moment: mostly one payment, now and then the same one twice."""
        dice = self._dice
        (client,) = dice.choices(self._clients, self._weights)
        (kind,) = dice.choices(list(_SHARES), list(_SHARES.values()))
        if kind is _Kind.TAX:
            payee, spread = dice.choice(TREASURY), 1.2
            purpose = f"Сплата {dice.choice(_TAXES)} за {_MONTHS[at.month - 2]}"
        elif kind is _Kind.LOAN:
            payee, spread = dice.choice(client.suppliers), 0.35
            purpose = "Поворотна фінансова допомога згідно договору, без ПДВ"
        else:
            payee, spread = self._seller(client, kind)
            purpose = f"Оплата за {dice.choice(_GOODS)} згідно рахунку {dice.randrange(1, 2_000)}"
        document = _document(client, payee, self._amount(payee, spread), purpose, at)
        if kind is not _Kind.SUPPLIER_TWICE:
            return [document]
        again = at + timedelta(seconds=dice.randrange(5, 600))
        return [document, replace(document, submitted_at=again)]

    def _seller(self, client: Client, kind: _Kind) -> tuple[Payee, float]:
        """Who gets paid for goods, and how far the amount may be from the usual one."""
        if kind is _Kind.STRANGER:
            return company(self._dice, 6_000_00, 1.5), 0
        if kind is _Kind.STOP_LIST:
            return self._dice.choice(STOP_LIST), 0
        return self._dice.choice(client.suppliers), 0.35

    def _amount(self, payee: Payee, spread: float) -> int:
        return _whole(payee.usual_amount * self._dice.lognormvariate(0, spread))

    def payroll(self, client: Client, at: datetime) -> list[Document]:
        """One file: the same moment for everybody in it."""
        kind = "Заробітна плата" if at.day < 15 else "Аванс"
        purpose = f"{kind} за {_MONTHS[at.month - 1]} {at.year}, податки сплачено"
        return [
            replace(_document(client, person, person.usual_amount, purpose, at), channel="file")
            for person in client.staff
        ]


def _document(client: Client, payee: Payee, amount: int, purpose: str, at: datetime) -> Document:
    return Document(
        id=0,
        client_code=client.code,
        payee_iban=payee.iban,
        payee_tax_id=payee.tax_id,
        amount=amount,
        purpose=purpose,
        channel=client.channel,
        submitted_at=at,
    )


def _pays_wages(client: Client, day: date) -> bool:
    """Twice a month, and on Monday when the day falls on a weekend."""
    for payday in (client.payday, client.payday + 14):
        due = day.replace(day=payday)
        if due.weekday() > 4:
            due += timedelta(days=7 - due.weekday())
        if due == day and client.staff:
            return True
    return False


def _whole(amount: float) -> int:
    """To whole hryvnias, and never nothing."""
    return max(round(amount / 100), 1) * 100
