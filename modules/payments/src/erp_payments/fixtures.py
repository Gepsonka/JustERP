"""The print format payments ships: the payment receipt (issue #526).

Printing makes the page from what is listed here, the same for all modules, and
keeps the format; without it payments has none. ``labels`` are Printing's texts
and this module's ``payments.print.*``.
"""

from __future__ import annotations

from typing import Any, Final
from uuid import UUID

from erp_core.services import get_service_registry

from erp_payments.documents import PAYMENT_ENTRY

__all__ = ["DEFAULT_FORMATS", "FORMATS_SERVICE", "ensure_default_formats"]

#: Printing's format seeding service (and feature).
FORMATS_SERVICE: Final = "printing.formats"

_PAID_OUT: Final = "doc.payment_type|default('') == 'Pay'"

RECEIPT_LAYOUT: Final[dict[str, Any]] = {
    "heading": f"labels.payment if {_PAID_OUT} else labels.receipt",
    "party": {
        "label": f"(labels.paid_to if {_PAID_OUT} else labels.received_from)",
        "field": "party",
    },
    "facts": [
        {"label": "labels.date", "field": "posting_date", "kind": "date"},
        {"label": "labels.reference", "field": "reference"},
        {"label": "labels.exchange_rate", "field": "exchange_rate", "kind": "exchange_rate"},
    ],
    "lines": {
        "title": "labels.invoices",
        "field": "allocations",
        "columns": [
            {"label": "labels.invoice", "field": "invoice_name"},
            {"label": "labels.paid_amount", "field": "allocated_amount", "kind": "money"},
        ],
    },
    "totals": [{"label": "labels.amount", "field": "amount", "kind": "money"}],
    "after_totals": [
        {
            # Known once the payment is submitted.
            "label": "labels.unallocated",
            "field": "unallocated_amount",
            "kind": "money",
            "when": "doc.docstatus|default(0) != 0 and doc.unallocated_amount|float != 0",
        }
    ],
    "notes": {"label": "labels.notes", "field": "remarks"},
}

#: The shipped formats, as Printing's service takes them.
DEFAULT_FORMATS: Final[tuple[dict[str, Any], ...]] = (
    {
        "key": "payments.payment_entry.receipt",
        "entity_key": PAYMENT_ENTRY,
        "title": "Payment Receipt",
        "layout": RECEIPT_LAYOUT,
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
