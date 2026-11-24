"""Payment money math (issue #61).

Pure functions over :class:`~decimal.Decimal`, mirroring the invoicing
module's rules without importing it (``ARCHITECTURE.md`` §9.11): the
transaction currency's own decimal places and rounding rule when master
data is available, two places half-up otherwise, and the ledger's fixed
two-decimal base scale. The currency lookups themselves go through the
``invoicing.invoices`` service; only these pure arithmetic helpers stay
local because a registry service adds no value to ``round``/``allocate``.
The payment voucher distributes its base total across allocation legs in
whole cents so it always balances exactly.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import ROUND_DOWN, ROUND_HALF_EVEN, ROUND_HALF_UP, ROUND_UP, Decimal, InvalidOperation
from typing import Final

__all__ = [
    "BASE_PLACES",
    "DEFAULT_PLACES",
    "DEFAULT_ROUNDING",
    "MAX_AMOUNT",
    "ROUNDINGS",
    "allocate_cents",
    "round_money",
    "to_decimal",
]

#: Ledger base scale: debit/credit legs carry at most two decimals.
BASE_PLACES: Final = 2
#: Fallback currency places when master data is unavailable (§9.12).
DEFAULT_PLACES: Final = 2
#: Fallback rounding rule when master data is unavailable.
DEFAULT_ROUNDING: Final = "half_up"
#: Outer bound on payment money (mirrors the column CHECK constraints).
MAX_AMOUNT: Final = Decimal("10000000000000000")

ROUNDINGS: Final = {
    "half_up": ROUND_HALF_UP,
    "half_even": ROUND_HALF_EVEN,
    "up": ROUND_UP,
    "down": ROUND_DOWN,
}


def to_decimal(value: object) -> Decimal:
    """Coerce a stored numeric to :class:`Decimal` (``None`` reads as zero)."""
    if value is None:
        return Decimal(0)
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return Decimal(0)
    return result


def round_money(value: Decimal, *, places: int, rounding: str = DEFAULT_ROUNDING) -> Decimal:
    """Round ``value`` to ``places`` with the currency's ``rounding`` rule."""
    mode = ROUNDINGS.get(rounding, ROUND_HALF_UP)
    return value.quantize(Decimal(1).scaleb(-places), rounding=mode)


def allocate_cents(weights: Sequence[Decimal], total_cents: int) -> list[int]:
    """Split ``total_cents`` across ``weights`` by largest remainder.

    Deterministic and non-negative: whole cents first, then the remaining
    cents go to the largest fractional parts (weight breaks ties), so the
    shares always add up to ``total_cents``.
    """
    positive = [max(weight, Decimal(0)) for weight in weights]
    weight_sum = sum(positive, Decimal(0))
    if total_cents <= 0 or weight_sum <= 0:
        return [0 for _ in positive]
    raw = [weight / weight_sum * total_cents for weight in positive]
    shares = [int(value) for value in raw]
    remainder = total_cents - sum(shares)
    if remainder > 0:
        order = sorted(
            range(len(raw)),
            key=lambda index: (raw[index] - shares[index], positive[index]),
            reverse=True,
        )
        for index in order[:remainder]:
            shares[index] += 1
    return shares
