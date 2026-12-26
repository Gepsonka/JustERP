"""The print formats invoicing ships (issue #526).

Printing makes the page from what is listed here, the same for all modules, and
keeps the formats; without it invoicing has none. ``labels`` are Printing's
texts and this module's ``invoicing.print.*``.

Every amount is a stored field. The amount already paid is not one, so an
invoice shows only what is still due. No claim that an invoice has all a country
asks for: a country module can ship a format of its own.
"""

from __future__ import annotations

from typing import Any, Final
from uuid import UUID

from erp_core.services import get_service_registry

from erp_invoicing.kinds import PURCHASE_INVOICE, SALES_INVOICE

__all__ = ["DEFAULT_FORMATS", "FORMATS_SERVICE", "ensure_default_formats"]

#: Printing's format seeding service (and feature).
FORMATS_SERVICE: Final = "printing.formats"

_TAX_NUMBER: Final = {"label": "labels.tax_number", "field": "tax_number"}
_COUNTRY: Final = {"label": "labels.country", "field": "party_country"}
_DUE_DATE: Final = {"label": "labels.due_date", "field": "due_date", "kind": "date"}
_SOURCE: Final = {"label": "labels.source_reference", "field": "source_reference"}
_EXCHANGE_RATE: Final = {
    "label": "labels.exchange_rate",
    "field": "exchange_rate",
    "kind": "exchange_rate",
}
_ITEM: Final = {"label": "labels.item", "field": "item"}
_QUANTITY: Final = {"label": "labels.quantity", "field": "qty", "kind": "number"}
_UNIT_PRICE: Final = {"label": "labels.unit_price", "field": "rate", "kind": "money"}
_LINE_TAX: Final = {"label": "labels.tax_rate", "field": "tax_rate", "kind": "tax_rate"}
_LINE_AMOUNT: Final = {"label": "labels.line_amount", "field": "amount", "kind": "money"}
_SUBTOTAL: Final = {"label": "labels.subtotal", "field": "subtotal", "kind": "money"}
_TAX: Final = {"label": "labels.tax", "field": "tax_total", "kind": "money"}
_GRAND_TOTAL: Final = {"label": "labels.grand_total", "field": "grand_total", "kind": "money"}
#: A draft has nothing due yet and a cancelled invoice nothing any more.
_STILL_DUE: Final = {
    "label": "labels.still_due",
    "field": "outstanding_amount",
    "kind": "money",
    "when": "doc.docstatus|default(0) == 1",
}
_REMARKS: Final = {"label": "labels.notes", "field": "remarks"}

SALES_INVOICE_LAYOUT: Final[dict[str, Any]] = {
    "heading": "labels.sales_invoice",
    "party": {"label": "labels.customer", "field": "customer", "fields": [_TAX_NUMBER, _COUNTRY]},
    "facts": [
        {"label": "labels.issue_date", "field": "posting_date", "kind": "date"},
        _DUE_DATE,
        _SOURCE,
        _EXCHANGE_RATE,
    ],
    "lines": {
        "field": "lines",
        "columns": [
            _ITEM,
            _QUANTITY,
            _UNIT_PRICE,
            {
                "label": "labels.discount",
                "field": "discount_percent",
                "kind": "percent",
                "when": "doc.discount_total|default(0)|float != 0",
            },
            _LINE_TAX,
            _LINE_AMOUNT,
        ],
    },
    "taxes": "tax_breakdown",
    "totals": [
        _SUBTOTAL,
        {
            "label": "labels.discount",
            "field": "discount_total",
            "kind": "money",
            "when": "doc.discount_total|float != 0",
        },
        _TAX,
        _GRAND_TOTAL,
    ],
    "after_totals": [_STILL_DUE],
    "notes": _REMARKS,
}

PURCHASE_INVOICE_LAYOUT: Final[dict[str, Any]] = {
    "heading": "labels.purchase_invoice",
    "subheading": "labels.internal",
    "party": {"label": "labels.supplier", "field": "supplier", "fields": [_TAX_NUMBER, _COUNTRY]},
    "facts": [
        {"label": "labels.posting_date", "field": "posting_date", "kind": "date"},
        _DUE_DATE,
        _SOURCE,
        _EXCHANGE_RATE,
        {"label": "labels.status", "field": "status", "kind": "option"},
    ],
    "lines": {
        "field": "lines",
        "columns": [_ITEM, _QUANTITY, _UNIT_PRICE, _LINE_TAX, _LINE_AMOUNT],
    },
    "taxes": "tax_breakdown",
    "totals": [_SUBTOTAL, _TAX, _GRAND_TOTAL],
    "after_totals": [_STILL_DUE],
    "notes": _REMARKS,
}

#: The shipped formats, as Printing's service takes them.
DEFAULT_FORMATS: Final[tuple[dict[str, Any], ...]] = (
    {
        "key": "invoicing.sales_invoice.standard",
        "entity_key": SALES_INVOICE,
        "title": "Standard Sales Invoice",
        "layout": SALES_INVOICE_LAYOUT,
    },
    {
        "key": "invoicing.purchase_invoice.standard",
        "entity_key": PURCHASE_INVOICE,
        "title": "Internal Purchase Invoice",
        "layout": PURCHASE_INVOICE_LAYOUT,
    },
)


async def ensure_default_formats(connection: Any, *, tenant_id: UUID) -> list[str]:
    """Insert the formats the tenant lacks; returns the titles of the new ones.

    Nothing happens without the printing module.
    """
    service = get_service_registry().optional(FORMATS_SERVICE)
    if service is None:
        return []
    inserted: list[str] = await service.ensure_defaults(
        connection, tenant_id=tenant_id, formats=DEFAULT_FORMATS
    )
    return inserted
