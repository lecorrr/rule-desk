"""The clients of the bank, whom they pay, and their payments.

Nobody here is real: every bank code in an account number starts with 00000, every tax code with 99.
The same seed gives the same bank and the same month.
"""

from __future__ import annotations


def iban(bank: int, account: int) -> str:
    """An account number with the right check digits."""
    rest = f"{bank:06d}{account:019d}"
    return f"UA{98 - int(rest + '301000') % 97:02d}{rest}"
