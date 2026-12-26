"""Default print formats shipped as purchasing module data (issue #49).

``ensure_default_formats`` is idempotent: it inserts the module formats
a tenant does not already have (matched by their ``key``, which never
changes) and never touches tenant rows — new titles, edits and disables
survive upgrades. The rows are written by the printing module's
``printing.formats`` service and marked ``is_system``, so the print editor
treats them like any shipped default. Without the service, or with its table missing (module
not installed), seeding reads as skip — purchasing degrades through
``uses``, never as a failure.
"""

from __future__ import annotations

from typing import Any, Final
from uuid import UUID

import asyncpg
from erp_core.services import get_service_registry

__all__ = ["DEFAULT_FORMATS", "ensure_default_formats"]

#: Printing's format seeding service (and feature).
FORMATS_SERVICE: Final = "printing.formats"

#: What the documents show; Printing makes the page, the same for all modules.
#: ``labels`` are its texts and this module's ``purchasing.print.*``.
ORDER_LAYOUT: Final[dict[str, Any]] = {
    "heading": "labels.purchase_order",
    "facts": [
        {"label": "labels.order_date", "field": "order_date", "kind": "date"},
        {"label": "labels.required_by", "field": "required_by_date", "kind": "date"},
        {"label": "labels.status", "field": "status", "kind": "option"},
    ],
    "lines": {
        "field": "lines",
        "columns": [
            {"label": "labels.item", "field": "item"},
            {"label": "labels.quantity", "field": "qty", "kind": "number"},
            {"label": "labels.unit_price", "field": "rate", "kind": "money"},
            {"label": "labels.tax_rate", "field": "tax_rate", "kind": "percent"},
            {"label": "labels.line_amount", "field": "amount", "kind": "money"},
        ],
    },
    "totals": [
        {"label": "labels.subtotal", "field": "subtotal", "kind": "money"},
        {"label": "labels.tax", "field": "tax_total", "kind": "money"},
        {"label": "labels.grand_total", "field": "grand_total", "kind": "money"},
    ],
}

RECEIPT_LAYOUT: Final[dict[str, Any]] = {
    "heading": "labels.purchase_receipt",
    "facts": [
        {"label": "labels.date", "field": "posting_date", "kind": "date"},
        {"label": "labels.purchase_order", "field": "purchase_order"},
        {"label": "labels.warehouse", "field": "warehouse"},
    ],
    "lines": {
        "field": "lines",
        "columns": [
            {"label": "labels.item", "field": "item"},
            {"label": "labels.quantity", "field": "qty", "kind": "number"},
        ],
    },
}

#: The shipped formats, as Printing's service takes them.
DEFAULT_FORMATS: Final[tuple[dict[str, Any], ...]] = (
    {
        "key": "purchasing.purchase_order.standard",
        "entity_key": "purchasing.PurchaseOrder",
        "title": "Standard Purchase Order",
        "layout": ORDER_LAYOUT,
    },
    {
        "key": "purchasing.purchase_receipt.standard",
        "entity_key": "purchasing.PurchaseReceipt",
        "title": "Standard Purchase Receipt",
        "layout": RECEIPT_LAYOUT,
    },
)


async def ensure_default_formats(connection: Any, *, tenant_id: UUID) -> list[str]:
    """Insert missing purchasing defaults for entities the tenant has.

    Returns the titles that were inserted (empty when everything already
    exists, no supported entity is enabled, or the printing module is
    not installed). Rows are marked ``is_system``: the API refuses to
    delete them (disable or copy).
    """
    service = get_service_registry().optional(FORMATS_SERVICE)
    if service is None:
        return []
    try:
        # A savepoint: this runs inside the enable transaction.
        async with connection.transaction():
            inserted: list[str] = await service.ensure_defaults(
                connection, tenant_id=tenant_id, formats=DEFAULT_FORMATS
            )
    except asyncpg.UndefinedTableError:
        return []
    return inserted
