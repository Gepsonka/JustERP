"""What a line is priced on before tax (issues #440, #456).

An invoice line on the terms of a source line bills that line's own price.
Two rules depend on it, and both compare :class:`Terms`: such a line takes
its share of the source's amounts (:mod:`erp_invoicing.shares`), and only an
invoice made of such lines may be worth zero
(:mod:`erp_invoicing.source_validation`).

The tax rate is not one of the terms, unlike on a delivery note
(``erp_sales.documents``): an invoice's tax comes from the tax provider,
which can apply another rate than the order's.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from erp_invoicing.currency import normalize_currency
from erp_invoicing.money import to_decimal

__all__ = ["Terms"]


@dataclass(frozen=True, slots=True)
class Terms:
    """Currency, rate and discount of an invoice line or of a source line."""

    currency: str
    rate: Decimal
    discount_percent: Decimal

    @classmethod
    def of(cls, line: Mapping[str, Any], *, currency: object) -> Terms:
        """The terms of an invoice line; ``currency`` is its invoice's."""
        return cls._stated(currency, line.get("rate"), line.get("discount_percent"))

    @classmethod
    def of_source(cls, line: Any, *, currency: object) -> Terms:
        """The terms of a source line; ``currency`` is its document's."""
        return cls._stated(currency, line.rate, line.discount_percent)

    @classmethod
    def _stated(cls, currency: object, rate: object, discount_percent: object) -> Terms:
        return cls(normalize_currency(currency), to_decimal(rate), to_decimal(discount_percent))
