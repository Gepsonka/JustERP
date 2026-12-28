"""Default print formats shipped as sales module data (issue #48).

The printing module owns the ``printing.print_format`` table and the
preview API; sales only contributes rows for its own entities through
the ``printing.formats`` service (``ARCHITECTURE.md`` §9.11: sales never
imports the printing package or writes its tables).
:func:`ensure_default_sales_formats` is idempotent: it inserts the
module formats a tenant does not already have (matched by their ``key``,
which never changes) and never touches tenant rows — new titles, edits
and disables survive upgrades. It runs only where the printing module
is installed and enabled for the tenant; elsewhere sales simply
has no print formats (``printing.formats`` is a ``skip`` feature
dependency). Tests call this helper explicitly after enabling both
modules, mirroring the printing suite.
"""

from __future__ import annotations

from typing import Any, Final
from uuid import UUID

from erp_core.services import get_service_registry

__all__ = ["DEFAULT_FORMATS", "ensure_default_sales_formats"]

#: Printing's format seeding service (and feature).
FORMATS_SERVICE: Final = "printing.formats"

_DISCOUNTED: Final = "doc.discount_total|default(0)|float != 0"
#: What the documents show; Printing makes the page, the same for all modules.
#: ``texts`` are its texts and this module's ``sales.print.*``.
_LINES: Final[dict[str, Any]] = {
    "field": "lines",
    "columns": [
        {"label": "texts.item", "field": "item", "kind": "link"},
        {"label": "texts.quantity", "field": "qty", "kind": "number"},
        {"label": "texts.unit_price", "field": "rate", "kind": "money"},
        {
            "label": "texts.discount",
            "field": "discount_percent",
            "kind": "percent",
            "when": _DISCOUNTED,
        },
        {"label": "texts.tax_rate", "field": "tax_rate", "kind": "percent"},
        # The amount of a sales line includes its tax.
        {"label": "texts.gross_amount", "field": "amount", "kind": "money"},
    ],
}
_TOTALS: Final[list[dict[str, Any]]] = [
    {"label": "texts.subtotal", "field": "subtotal", "kind": "money"},
    {
        "label": "texts.discount",
        "field": "discount_total",
        "kind": "deduction",
        "when": _DISCOUNTED,
    },
    {
        "label": "texts.net_total",
        "field": "subtotal",
        "less": "discount_total",
        "kind": "money",
        "when": _DISCOUNTED,
    },
    {"label": "texts.tax", "field": "tax_total", "kind": "money"},
    {"label": "texts.grand_total", "field": "grand_total", "kind": "money"},
]
#: Links print the title of the record, for those who may read it.
_CUSTOMER: Final = {"label": "texts.customer", "field": "customer", "kind": "link"}
_NOTES: Final = {"label": "texts.notes", "field": "notes"}
_STATUS: Final = {"label": "texts.status", "field": "status", "kind": "option"}

QUOTATION_LAYOUT: Final[dict[str, Any]] = {
    "heading": "texts.quotation",
    "party": _CUSTOMER,
    "facts": [{"label": "texts.valid_until", "field": "valid_until", "kind": "date"}, _STATUS],
    "lines": _LINES,
    "totals": _TOTALS,
    "notes": _NOTES,
}

ORDER_LAYOUT: Final[dict[str, Any]] = {
    "heading": "texts.sales_order",
    "party": _CUSTOMER,
    "facts": [
        {"label": "texts.order_date", "field": "order_date", "kind": "date"},
        {"label": "texts.delivery_date", "field": "delivery_date", "kind": "date"},
        _STATUS,
    ],
    "lines": _LINES,
    "totals": _TOTALS,
    "notes": _NOTES,
}

DELIVERY_LAYOUT: Final[dict[str, Any]] = {
    "heading": "texts.delivery_note",
    "party": _CUSTOMER,
    "facts": [
        {"label": "texts.date", "field": "posting_date", "kind": "date"},
        {"label": "texts.sales_order", "field": "sales_order", "kind": "link"},
    ],
    "lines": _LINES,
    "totals": _TOTALS,
    "notes": _NOTES,
}

#: The shipped formats, as Printing's service takes them.
DEFAULT_FORMATS: Final[tuple[dict[str, Any], ...]] = (
    {
        "key": "sales.quotation.standard",
        "entity_key": "sales.Quotation",
        "title": "Standard Quotation",
        "layout": QUOTATION_LAYOUT,
    },
    {
        "key": "sales.sales_order.standard",
        "entity_key": "sales.SalesOrder",
        "title": "Standard Sales Order",
        "layout": ORDER_LAYOUT,
    },
    {
        "key": "sales.delivery_note.standard",
        "entity_key": "sales.DeliveryNote",
        "title": "Standard Delivery Note",
        "layout": DELIVERY_LAYOUT,
    },
)


async def ensure_default_sales_formats(connection: Any, *, tenant_id: UUID) -> list[str]:
    """Insert missing sales defaults for entities the tenant has.

    Returns the titles that were inserted (empty when everything already
    exists, printing is not installed, or printing is not enabled for
    the tenant). Rows are marked ``is_system``: the API refuses to
    delete them (disable or copy).
    """
    enabled = await connection.fetchval(
        "SELECT state FROM meta.tenant_module WHERE tenant_id = $1 AND module = 'printing'",
        tenant_id,
    )
    if enabled != "enabled":
        return []
    service = get_service_registry().optional(FORMATS_SERVICE)
    if service is None:
        return []
    inserted: list[str] = await service.ensure_defaults(
        connection, tenant_id=tenant_id, formats=DEFAULT_FORMATS
    )
    return inserted
