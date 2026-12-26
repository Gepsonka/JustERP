"""Invoice money math: rounding and allocation (issue #60).

Pure functions over :class:`~decimal.Decimal` — never float. Rounding
follows the invoice currency's own decimal places and rule (from
``masterdata.currency`` when that optional module is enabled, else two
places half-up); the caller resolves those and passes them in.

Lines are priced with :mod:`erp_core.line_amounts`, and the tax engine
(``erp_core.tax``) owns tax calculation.

The general-ledger base legs always carry two decimals
(``erp_accounting.rules.BASE_PLACES``), so :func:`allocate_cents`
distributes a voucher's base total across accounts in smallest units
and guarantees the legs add up exactly.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import ROUND_HALF_UP, Decimal
from typing import Final

from erp_core.tax.types import ROUNDINGS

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

#: Outer bound on invoice money (mirrors the column CHECK constraints).
MAX_AMOUNT: Final = Decimal(10000000000000000)

#: Rounding rule names stored on ``masterdata.Currency.rounding`` (shared with the kernel).


def to_decimal(value: object) -> Decimal:
    """Coerce a stored numeric to :class:`Decimal` (``None`` reads as zero)."""
    if value is None:
        return Decimal(0)
    return Decimal(str(value))


def round_money(value: Decimal, *, places: int, rounding: str = DEFAULT_ROUNDING) -> Decimal:
    """Round ``value`` to ``places`` with the currency's ``rounding`` rule."""
    try:
        mode = ROUNDINGS[rounding]
    except KeyError:
        mode = ROUND_HALF_UP
    return value.quantize(Decimal(1).scaleb(-places), rounding=mode)


def allocate_cents(weights: Sequence[Decimal], total_cents: int) -> list[int]:
    """Split ``total_cents`` across ``weights`` by largest remainder.

    Used to turn a voucher's base-currency total into per-account legs
    that add up exactly. The result is deterministic: whole cents first,
    then the remaining cents go to the largest fractional parts (weight
    breaks ties), so no leg is negative and the sum is ``total_cents``.
    Non-positive weights receive nothing.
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
