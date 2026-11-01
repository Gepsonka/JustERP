"""Server-side purchase order totals (issue #49).

The totals controller: the client never supplies money. Every purchase
order write recomputes each line amount and the header totals from
``qty``/``rate``/``tax_rate`` through this module — in
:class:`~decimal.Decimal`, never float — so values the client sends
never survive (the order hooks overwrite them on every write).

Rounding goes through the ``masterdata.currency`` service when that
module is enabled and falls back to plain 2-decimal half-up otherwise
(``ARCHITECTURE.md`` §9.12): the manifest declares the feature as
``uses`` with ``skip``, and :func:`resolve_rounder` degrades instead of
failing when the provider is absent.

The write path validates the parent before its child rows exist, so no
controller or hook ever sees the final line set at validate time — the
order hooks apply these pure functions in ``after_insert`` /
``after_update``, the earliest point with database-visible lines.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Final

__all__ = [
    "CENTS_PER_UNIT",
    "CURRENCY_SERVICE",
    "OrderLineInput",
    "OrderTotals",
    "compute_line_amount",
    "compute_order_totals",
    "resolve_rounder",
    "to_cents",
    "to_decimal",
]

#: Service name the rounder resolves through (``ARCHITECTURE.md`` §10.7).
CURRENCY_SERVICE: Final = "masterdata.currency"

#: Minor units per major unit: the workflow threshold routes on cents.
CENTS_PER_UNIT: Final = 100

#: Fallback money precision (2 decimals, e.g. USD) without masterdata.
_FALLBACK_PLACES: Final = 2


def to_decimal(value: Any) -> Decimal:
    """Coerce a stored numeric to :class:`Decimal` without touching float."""
    if isinstance(value, Decimal):
        return value
    if isinstance(value, bool):
        raise ValueError(f"Invalid money value {value!r}: expected a number.")
    if isinstance(value, int):
        return Decimal(value)
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError(f"Invalid money value {value!r}: not a decimal number.") from exc


def _quantize_2(value: Decimal) -> Decimal:
    """Round to 2 decimals, half-up (the no-masterdata fallback)."""
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def resolve_rounder(services: Any) -> Callable[[Decimal], Decimal]:
    """Money rounder honoring ``masterdata.currency`` when present.

    Returns the currency service's own rounding (2 decimals) while that
    module is enabled, else the plain 2-decimal half-up fallback. Never
    raises: an absent or incompatible provider reads as unavailable, per
    the ``skip`` fallback in the manifest.
    """
    if services is not None:
        try:
            provider = services.optional(CURRENCY_SERVICE)
        except Exception:  # pragma: no cover - the registry never raises
            provider = None
        if provider is not None:
            rounder = getattr(provider, "round", None)
            if callable(rounder):

                def _round(value: Decimal) -> Decimal:
                    return to_decimal(rounder(value, decimal_places=_FALLBACK_PLACES))

                return _round
    return _quantize_2


@dataclass(frozen=True, slots=True)
class OrderLineInput:
    """One order line's pricing inputs, as stored (decimals or ints)."""

    qty: Any
    rate: Any
    tax_rate: Any


@dataclass(frozen=True, slots=True)
class OrderTotals:
    """Recomputed order money: header totals plus the approval cents."""

    subtotal: Decimal
    tax_total: Decimal
    grand_total: Decimal
    approval_cents: int


def compute_line_amount(
    line: OrderLineInput | Mapping[str, Any],
    round_amount: Callable[[Decimal], Decimal] = _quantize_2,
) -> Decimal:
    """One line's amount: ``qty x rate`` plus tax, rounded once.

    Takes either an :class:`OrderLineInput` or a mapping with
    ``qty``/``rate``/``tax_rate`` keys (a stored row or an API payload),
    so the order hooks and the tests share this single formula.
    """
    if isinstance(line, Mapping):
        qty = line["qty"]
        rate = line.get("rate") or 0
        tax_rate = line.get("tax_rate") or 0
    else:
        qty, rate, tax_rate = line.qty, line.rate or 0, line.tax_rate or 0
    base = to_decimal(qty) * to_decimal(rate)
    return round_amount(base + base * to_decimal(tax_rate) / Decimal(100))


def compute_order_totals(
    lines: Iterable[OrderLineInput | Mapping[str, Any]],
    round_amount: Callable[[Decimal], Decimal] = _quantize_2,
) -> OrderTotals:
    """Header totals over stored lines: pre-tax subtotal, tax, grand total.

    The subtotal sums rounded pre-tax line nets, the tax total sums
    rounded per-line tax slices, and the grand total rounds their sum —
    one deterministic formula for every write path. ``approval_cents``
    is the grand total in minor units for the workflow threshold.
    """
    subtotal = Decimal("0.00")
    tax_total = Decimal("0.00")
    for line in lines:
        if isinstance(line, Mapping):
            qty = line["qty"]
            rate = line.get("rate") or 0
            tax_rate = line.get("tax_rate") or 0
        else:
            qty, rate, tax_rate = line.qty, line.rate or 0, line.tax_rate or 0
        net = to_decimal(qty) * to_decimal(rate)
        subtotal += round_amount(net)
        tax_total += round_amount(net * to_decimal(tax_rate) / Decimal(100))
    grand_total = round_amount(subtotal + tax_total)
    return OrderTotals(
        subtotal=subtotal,
        tax_total=tax_total,
        grand_total=grand_total,
        approval_cents=to_cents(grand_total),
    )


def to_cents(value: Decimal | str | int) -> int:
    """Grand-total minor units for the workflow threshold (half-up)."""
    return int((to_decimal(value) * CENTS_PER_UNIT).to_integral_value(rounding=ROUND_HALF_UP))
