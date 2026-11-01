"""Sales owner controllers: header guards plus the totals computation.

Each sales document has exactly one owning controller class, registered
from :meth:`SalesModule.register` with ``ctx.controllers.register_owner``
(``ARCHITECTURE.md`` §10.4). Other modules change the math with
``@extends`` mixins instead of editing this file.

``validate`` runs on every create and update through the generic write
path, but the engine hands the controller only the parent columns: the
not-yet-written child rows live in the child table, not in ``doc``
(see ``erp_api.resource.write``), so line math cannot run there. The
line math lives in :meth:`SalesDocumentController.compute_totals` — the
single implementation of the money rules — and the module's
``after_insert`` / ``after_update`` hooks call it once the lines are in
the database, then persist the computed totals. ``validate`` keeps the
header guards that need no lines (dates that must order).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from decimal import Decimal
from typing import Any

from erp_core.controllers import Controller

from erp_sales.totals import (
    DEFAULT_DECIMAL_PLACES,
    DEFAULT_ROUNDING,
    Totals,
    compute_totals,
)

__all__ = [
    "DeliveryNoteController",
    "QuotationController",
    "SalesDocumentController",
    "SalesOrderController",
]


def _as_date(value: Any) -> date | None:
    """Coerce a document date value to :class:`date`, or ``None`` when empty."""
    if value is None or value == "":
        return None
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        return None


class SalesDocumentController(Controller):
    """Shared totals computation for the three sales documents."""

    def compute_totals(
        self,
        lines: Sequence[Mapping[str, Any]],
        *,
        decimal_places: int = DEFAULT_DECIMAL_PLACES,
        rounding: str = DEFAULT_ROUNDING,
    ) -> Totals:
        """Price every line and sum the header totals (exact sums of rounded lines)."""
        return compute_totals(lines, decimal_places=decimal_places, rounding=rounding)

    def line_rate(self, line: Mapping[str, Any]) -> Decimal | None:
        """The line's rate as :class:`Decimal`, or ``None`` when left empty."""
        raw = line.get("rate")
        if raw is None or raw == "":
            return None
        return raw if isinstance(raw, Decimal) else Decimal(str(raw))


class QuotationController(SalesDocumentController):
    """Owner of ``sales.Quotation``: quotes carry no date ordering to guard."""

    async def validate(self) -> None:
        """Header guards for quotations (line math runs post-write)."""
        await super().validate()


class SalesOrderController(SalesDocumentController):
    """Owner of ``sales.SalesOrder``: the delivery date must not precede the order."""

    async def validate(self) -> None:
        """Refuse a delivery date before the order date."""
        await super().validate()
        order_date = _as_date(self.doc.get("order_date"))
        delivery_date = _as_date(self.doc.get("delivery_date"))
        if order_date is not None and delivery_date is not None and delivery_date < order_date:
            from erp_core import errors as _errors

            raise _errors.ValidationError(
                "Invalid sales.SalesOrder document: delivery_date is before order_date",
                field_errors=[
                    {
                        "field": "delivery_date",
                        "message": "delivery_date must not be before order_date",
                    }
                ],
            )


class DeliveryNoteController(SalesDocumentController):
    """Owner of ``sales.DeliveryNote``: shipments carry no date ordering to guard."""

    async def validate(self) -> None:
        """Header guards for delivery notes (line math runs post-write)."""
        await super().validate()
