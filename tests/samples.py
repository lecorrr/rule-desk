"""Documents, rules and strategies that several tests share."""

from __future__ import annotations

from lab.bank import world as bank_world


def iban(number: int) -> str:
    return bank_world.iban(0, number)
