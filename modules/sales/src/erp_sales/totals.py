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

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Final

from erp_core.line_amounts import NOTHING, LineAmounts, price_amounts

__all__ = [
    "DEFAULT_DECIMAL_PLACES",
    "DEFAULT_ROUNDING",
    "Totals",
    "compute_totals",
    "price_line",
    "stored_amounts",
    "sum_amounts",
]

#: Fallback rounding when ``masterdata.currency`` is unavailable (§9.12).
DEFAULT_DECIMAL_PLACES: Final = 2
DEFAULT_ROUNDING: Final = "half_up"


@dataclass(frozen=True, slots=True)
class Totals:
    """Header totals: the rounded sums over every line."""

    subtotal: Decimal
    discount_total: Decimal
    tax_total: Decimal
    grand_total: Decimal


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
) -> LineAmounts:
    """Price one line: gross, discount and tax, each rounded.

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
    return price_amounts(
        qty,
        rate,
        discount_percent=discount_percent,
        tax_rate=tax_rate,
        places=decimal_places,
        rounding=rounding,
    )


def stored_amounts(row: Mapping[str, Any]) -> LineAmounts | None:
    """What a saved delivery note line says; ``None`` when it states no amounts.

    Its ``amount`` includes the tax.
    """
    if row["tax_amount"] is None:
        return None
    net = row["amount"] - row["tax_amount"]
    return LineAmounts(net + row["discount_amount"], row["discount_amount"], row["tax_amount"])


def sum_amounts(lines: Iterable[LineAmounts]) -> Totals:
    """Sum priced lines into the header totals (exact sums)."""
    total = sum(lines, NOTHING)
    return Totals(
        subtotal=total.gross,
        discount_total=total.discount,
        tax_total=total.tax,
        grand_total=total.total,
    )


def compute_totals(
    lines: Sequence[Mapping[str, Any]],
    *,
    decimal_places: int = DEFAULT_DECIMAL_PLACES,
    rounding: str = DEFAULT_ROUNDING,
) -> Totals:
    """Price every line and sum the header totals."""
    return sum_amounts(
        price_line(line, where=f"lines[{index}]", decimal_places=decimal_places, rounding=rounding)
        for index, line in enumerate(lines)
    )
