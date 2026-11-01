"""Money math for sales documents (issue #48, ``ARCHITECTURE.md`` §10.4).

Every amount stays :class:`~decimal.Decimal` — never float. Line and
header totals round with the document currency's own ``decimal_places``
and ``rounding`` rule when the optional master data module is enabled
(``masterdata.currency`` feature, read feature-gated from
``masterdata.currency`` like the inventory UOM check); otherwise plain
2-decimal half-up rounding applies. The owner controllers own
:meth:`compute_totals` on top of these helpers; the write hooks call it
after every create and update, when the child rows are in the database.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_DOWN, ROUND_HALF_EVEN, ROUND_HALF_UP, ROUND_UP, Decimal
from typing import Any, Final

__all__ = [
    "DEFAULT_DECIMAL_PLACES",
    "DEFAULT_ROUNDING",
    "ROUNDINGS",
    "LineTotals",
    "Totals",
    "compute_totals",
    "price_line",
    "round_money",
]

#: Fallback rounding when ``masterdata.currency`` is unavailable (§9.12).
DEFAULT_DECIMAL_PLACES: Final = 2
DEFAULT_ROUNDING: Final = "half_up"

#: Rounding rule names stored on ``masterdata.Currency.rounding``.
ROUNDINGS: Final = {
    "half_up": ROUND_HALF_UP,
    "half_even": ROUND_HALF_EVEN,
    "up": ROUND_UP,
    "down": ROUND_DOWN,
}


@dataclass(frozen=True, slots=True)
class LineTotals:
    """One priced line: the rounded base, discount, tax and amount."""

    base: Decimal
    discount: Decimal
    tax: Decimal
    amount: Decimal


@dataclass(frozen=True, slots=True)
class Totals:
    """Header totals: the rounded sums over every line."""

    subtotal: Decimal
    discount_total: Decimal
    tax_total: Decimal
    grand_total: Decimal


def round_money(
    amount: Decimal,
    *,
    decimal_places: int = DEFAULT_DECIMAL_PLACES,
    rounding: str = DEFAULT_ROUNDING,
) -> Decimal:
    """Round ``amount`` to ``decimal_places`` with the ``rounding`` rule.

    ``rounding`` is one of ``half_up`` (default), ``half_even``, ``up``
    (away from zero) or ``down`` (toward zero) — the values stored on
    ``masterdata.Currency.rounding``. Amounts never pass through float:
    anything that is not already a :class:`Decimal` is rejected.
    """
    if not isinstance(amount, Decimal):
        raise ValueError(f"Invalid amount {amount!r}: pass Decimal, never float.")
    if (
        not isinstance(decimal_places, int)
        or isinstance(decimal_places, bool)
        or not 0 <= decimal_places <= 6
    ):
        raise ValueError(
            f"Invalid decimal_places {decimal_places!r}: expected an int between 0 and 6."
        )
    try:
        mode = ROUNDINGS[rounding]
    except KeyError as exc:
        raise ValueError(
            f"Invalid rounding {rounding!r}: expected one of {sorted(ROUNDINGS)}."
        ) from exc
    return amount.quantize(Decimal(1).scaleb(-decimal_places), rounding=mode)


def _percent(value: Any, *, field: str, where: str) -> Decimal:
    """Coerce a line percent to :class:`Decimal`, rejecting negatives and > 100."""
    try:
        percent = value if isinstance(value, Decimal) else Decimal(str(value))
    except Exception as exc:
        raise ValueError(f"Invalid {where}.{field}: {value!r} is not numeric.") from exc
    if percent < 0 or percent > 100:
        raise ValueError(f"Invalid {where}.{field}: {value!r} must be between 0 and 100.")
    return percent


def _qty(value: Any, *, where: str) -> Decimal:
    """Coerce a line quantity to :class:`Decimal`, rejecting zero and negatives."""
    try:
        qty = value if isinstance(value, Decimal) else Decimal(str(value))
    except Exception as exc:
        raise ValueError(f"Invalid {where}.qty: {value!r} is not numeric.") from exc
    if qty <= 0:
        raise ValueError(f"Invalid {where}.qty: {value!r} must be positive.")
    return qty


def price_line(
    line: Mapping[str, Any],
    *,
    where: str = "lines[?]",
    decimal_places: int = DEFAULT_DECIMAL_PLACES,
    rounding: str = DEFAULT_ROUNDING,
) -> LineTotals:
    """Price one line: base, discount, tax and amount, each rounded.

    ``line`` carries ``qty`` (> 0), ``rate`` and the optional
    ``discount_percent`` / ``tax_rate`` percents (0-100). Every step
    rounds with the document currency's rule, so the header totals below
    are exact sums of rounded lines.
    """
    qty = _qty(line.get("qty"), where=where)
    raw_rate = line.get("rate")
    if raw_rate is None:
        raise ValueError(f"Invalid {where}.rate: a rate is required (no price was found).")
    try:
        rate = raw_rate if isinstance(raw_rate, Decimal) else Decimal(str(raw_rate))
    except Exception as exc:
        raise ValueError(f"Invalid {where}.rate: {raw_rate!r} is not numeric.") from exc
    if rate < 0:
        raise ValueError(f"Invalid {where}.rate: {raw_rate!r} must not be negative.")
    discount_percent = _percent(
        line.get("discount_percent", 0), field="discount_percent", where=where
    )
    tax_rate = _percent(line.get("tax_rate", 0), field="tax_rate", where=where)
    base = round_money(qty * rate, decimal_places=decimal_places, rounding=rounding)
    discount = round_money(
        base * discount_percent / Decimal(100), decimal_places=decimal_places, rounding=rounding
    )
    taxable = base - discount
    tax = round_money(
        taxable * tax_rate / Decimal(100), decimal_places=decimal_places, rounding=rounding
    )
    return LineTotals(base=base, discount=discount, tax=tax, amount=taxable + tax)


def compute_totals(
    lines: Sequence[Mapping[str, Any]],
    *,
    decimal_places: int = DEFAULT_DECIMAL_PLACES,
    rounding: str = DEFAULT_ROUNDING,
) -> Totals:
    """Sum rounded line totals into the header totals (exact sums)."""
    subtotal = Decimal(0)
    discount_total = Decimal(0)
    tax_total = Decimal(0)
    grand_total = Decimal(0)
    for index, line in enumerate(lines):
        priced = price_line(
            line, where=f"lines[{index}]", decimal_places=decimal_places, rounding=rounding
        )
        subtotal += priced.base
        discount_total += priced.discount
        tax_total += priced.tax
        grand_total += priced.amount
    return Totals(
        subtotal=subtotal,
        discount_total=discount_total,
        tax_total=tax_total,
        grand_total=grand_total,
    )
