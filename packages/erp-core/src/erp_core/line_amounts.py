"""The amounts of one document line, and its share when billed in parts (issue #440).

Orders, delivery notes and invoices price a line with the same steps, so
an invoice shows exactly what its order shows. Every step is rounded with
the currency's own places and rule:

1. gross: quantity x rate
2. discount: a percentage of the gross
3. tax: a percentage of the gross less the discount

A line delivered or billed in parts is rounded once per part, and those
roundings need not add up: 3 x 33.335 is 100.01, but three single units
are 100.02. :func:`part_amounts` prices a part as the difference between
everything taken so far and what was taken before, so the parts always add
up to the whole line.

Pure functions over :class:`~decimal.Decimal`, never float.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from decimal import Decimal
from typing import Final

from erp_core.tax.types import ROUNDINGS

__all__ = ["NOTHING", "LineAmounts", "LinePart", "part_amounts", "price_amounts"]


@dataclass(frozen=True, slots=True)
class LineAmounts:
    """One line's money, each figure rounded to the currency."""

    gross: Decimal
    discount: Decimal
    tax: Decimal

    @property
    def net(self) -> Decimal:
        """What is charged before tax."""
        return self.gross - self.discount

    @property
    def total(self) -> Decimal:
        """What is charged, tax included."""
        return self.net + self.tax

    def __add__(self, other: LineAmounts) -> LineAmounts:
        return LineAmounts(
            self.gross + other.gross, self.discount + other.discount, self.tax + other.tax
        )

    def __sub__(self, other: LineAmounts) -> LineAmounts:
        return LineAmounts(
            self.gross - other.gross, self.discount - other.discount, self.tax - other.tax
        )

    def at_most(self, other: LineAmounts) -> LineAmounts:
        """The smaller net, discount and tax of the two."""
        return self._each(min, other)

    def at_least(self, other: LineAmounts) -> LineAmounts:
        """The larger net, discount and tax of the two."""
        return self._each(max, other)

    def _each(self, pick: Callable[[Decimal, Decimal], Decimal], other: LineAmounts) -> LineAmounts:
        discount = pick(self.discount, other.discount)
        return LineAmounts(
            gross=pick(self.net, other.net) + discount,
            discount=discount,
            tax=pick(self.tax, other.tax),
        )


#: The sum of no lines.
NOTHING: Final = LineAmounts(Decimal(0), Decimal(0), Decimal(0))


@dataclass(frozen=True, slots=True)
class LinePart:
    """A quantity of a line and the amounts it was priced at."""

    qty: Decimal
    amounts: LineAmounts


def price_amounts(
    qty: Decimal,
    rate: Decimal,
    *,
    discount_percent: Decimal = Decimal(0),
    tax_rate: Decimal = Decimal(0),
    places: int,
    rounding: str,
) -> LineAmounts:
    """Price ``qty`` units. ``rounding`` is a key of ``ROUNDINGS``."""
    unit, mode = Decimal(1).scaleb(-places), ROUNDINGS[rounding]
    gross = (qty * rate).quantize(unit, rounding=mode)
    discount = (gross * discount_percent / 100).quantize(unit, rounding=mode)
    tax = ((gross - discount) * tax_rate / 100).quantize(unit, rounding=mode)
    return LineAmounts(gross=gross, discount=discount, tax=tax)


def part_amounts(
    qty: Decimal,
    *,
    whole: LinePart,
    taken: Iterable[LinePart],
    price: Callable[[Decimal], LineAmounts],
) -> LineAmounts:
    """Price ``qty`` units of ``whole``, of which ``taken`` are already priced.

    ``price`` prices any quantity on the line's own terms. The part that
    completes the line takes exactly what is left of ``whole``.

    Until then the parts together never take more than ``whole``, nor does a
    part take less than nothing: ``whole`` can be a share itself, worth less
    than its own arithmetic, and earlier parts can hold more than the quantity
    so far is worth after some were cancelled and billed again. Net, discount
    and tax are limited separately, so the last part always finds what it needs.
    Beyond the whole quantity, a part has its own price.
    """
    reached, before = qty, NOTHING
    for part in taken:
        reached += part.qty
        before += part.amounts
    if reached == whole.qty:
        target = whole.amounts
    elif reached < whole.qty:
        target = price(reached).at_most(whole.amounts)
    else:
        target = price(reached)
    return (target - before).at_least(NOTHING)
