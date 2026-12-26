"""Reading published numbers: exact decimals, never floats."""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Final

from erp_exchange_rates.providers.base import UNEXPECTED_ANSWER, ProviderError

__all__ = ["positive_decimal"]

_PLAIN: Final = re.compile(r"\d{1,12}(\.\d{1,12})?", re.ASCII)


def positive_decimal(text: str, *, where: str) -> Decimal:
    """``text`` (digits with an optional decimal point) as a positive decimal."""
    if _PLAIN.fullmatch(text):
        value = Decimal(text)
        if value > 0:
            return value
    raise ProviderError(UNEXPECTED_ANSWER, f"{where}: {text[:40]!r} is not a positive number")
