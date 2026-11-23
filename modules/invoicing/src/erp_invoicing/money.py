"""Invoice money math: line amounts, tax and totals (issue #60).

Pure functions over :class:`~decimal.Decimal` — never float. Rounding
follows the invoice currency's own decimal places and rule (from
``masterdata.currency`` when that optional module is enabled, else two
places half-up); the caller resolves those and passes them in. The tax
calculation is deliberately a small seam (#63 replaces it with the tax
engine and country packs): each line carries a rate on its own amount,
and the document total is the sum of the rounded line taxes.

The general-ledger base legs always carry two decimals
(``erp_accounting.rules.BASE_PLACES``), so :func:`allocate_cents`
distributes a voucher's base total across accounts in smallest units
and guarantees the legs add up exactly.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_DOWN, ROUND_HALF_EVEN, ROUND_HALF_UP, ROUND_UP, Decimal
from typing import Final

__all__ = [
    "BASE_PLACES",
    "DEFAULT_PLACES",
    "DEFAULT_ROUNDING",
    "MAX_AMOUNT",
    "ROUNDINGS",
    "InvoiceTotals",
    "allocate_cents",
    "compute_totals",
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
MAX_AMOUNT: Final = Decimal("10000000000000000")

#: Rounding rule names stored on ``masterdata.Currency.rounding``.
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
    return Decimal(str(value))


def round_money(value: Decimal, *, places: int, rounding: str = DEFAULT_ROUNDING) -> Decimal:
    """Round ``value`` to ``places`` with the currency's ``rounding`` rule."""
    try:
        mode = ROUNDINGS[rounding]
    except KeyError:
        mode = ROUND_HALF_UP
    return value.quantize(Decimal(1).scaleb(-places), rounding=mode)


@dataclass(frozen=True, slots=True)
class InvoiceTotals:
    """Server-computed invoice amounts in the invoice currency."""

    subtotal: Decimal
    tax_total: Decimal
    grand_total: Decimal
    line_amounts: tuple[Decimal, ...]


def compute_totals(
    lines: Sequence[Mapping[str, object]],
    *,
    places: int,
    rounding: str = DEFAULT_ROUNDING,
) -> InvoiceTotals:
    """Price every line and total the document.

    ``lines`` entries carry ``qty``, ``rate`` and ``tax_rate`` (stored
    columns or plain mappings). A line amount is ``round(qty * rate)`` and
    its tax ``round(amount * tax_rate / 100)``; the subtotal, tax total
    and grand total are the sums, so every stored number agrees with the
    ones the ledger posts.
    """
    amounts: list[Decimal] = []
    tax_total = Decimal(0)
    subtotal = Decimal(0)
    for line in lines:
        amount = round_money(
            to_decimal(line.get("qty")) * to_decimal(line.get("rate")),
            places=places,
            rounding=rounding,
        )
        tax = round_money(
            amount * to_decimal(line.get("tax_rate")) / Decimal(100),
            places=places,
            rounding=rounding,
        )
        amounts.append(amount)
        subtotal += amount
        tax_total += tax
    return InvoiceTotals(
        subtotal=subtotal,
        tax_total=tax_total,
        grand_total=subtotal + tax_total,
        line_amounts=tuple(amounts),
    )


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
