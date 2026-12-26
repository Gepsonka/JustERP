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

#: Links print the title of the record, for those who may read it.
_SUPPLIER: Final = {"label": "texts.supplier", "field": "supplier", "kind": "link"}

#: What the documents show; Printing makes the page, the same for all modules.
#: ``texts`` are its texts and this module's ``purchasing.print.*``.
ORDER_LAYOUT: Final[dict[str, Any]] = {
    "heading": "texts.purchase_order",
    "party": _SUPPLIER,
    "facts": [
        {"label": "texts.order_date", "field": "order_date", "kind": "date"},
        {"label": "texts.required_by", "field": "required_by_date", "kind": "date"},
        {"label": "texts.status", "field": "status", "kind": "option"},
    ],
    "lines": {
        "field": "lines",
        "columns": [
            {"label": "texts.item", "field": "item", "kind": "link"},
            {"label": "texts.quantity", "field": "qty", "kind": "number"},
            {"label": "texts.unit_price", "field": "rate", "kind": "money"},
            {"label": "texts.tax_rate", "field": "tax_rate", "kind": "percent"},
            {"label": "texts.line_amount", "field": "amount", "kind": "money"},
        ],
    },
    "totals": [
        {"label": "texts.subtotal", "field": "subtotal", "kind": "money"},
        {"label": "texts.tax", "field": "tax_total", "kind": "money"},
        {"label": "texts.grand_total", "field": "grand_total", "kind": "money"},
    ],
}

RECEIPT_LAYOUT: Final[dict[str, Any]] = {
    "heading": "texts.purchase_receipt",
    "party": _SUPPLIER,
    "facts": [
        {"label": "texts.date", "field": "posting_date", "kind": "date"},
        {"label": "texts.purchase_order", "field": "purchase_order", "kind": "link"},
        {"label": "texts.warehouse", "field": "warehouse", "kind": "link"},
    ],
    "lines": {
        "field": "lines",
        "columns": [
            {"label": "texts.item", "field": "item", "kind": "link"},
            {"label": "texts.quantity", "field": "qty", "kind": "number"},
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
