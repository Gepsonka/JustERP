"""The print formats invoicing ships (issue #526).

Printing makes the page from what is listed here, the same for all modules, and
keeps the formats; without it invoicing has none. ``texts`` are Printing's
texts and this module's ``invoicing.print.*``.

Our company, the customer or supplier and the bank account are the copies that the
invoice stores (issue #527), so an old invoice prints the same after a move, and an
anonymized one without the person. A draft stores no company yet.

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

_TAX_NUMBER: Final = {"label": "texts.tax_number", "field": "tax_number"}
#: The country the tax goes by; an address names its own.
_COUNTRY: Final = {
    "label": "texts.country",
    "field": "party_country",
    "kind": "country",
    "when": "not doc.party_address_country|default('')",
}
_PARTY_ADDRESS: Final = {
    "street": ["party_address_line1", "party_address_line2"],
    "postal_code": "party_postal_code",
    "city": "party_city",
    "country": "party_address_country",
}
#: Our company: the seller of a sales invoice, the buyer of a purchase invoice.
_COMPANY: Final = {
    "field": "company_name",
    "address": {
        "street": ["company_address_line1", "company_address_line2"],
        "postal_code": "company_postal_code",
        "city": "company_city",
        "country": "company_country",
    },
    "fields": [
        {"label": "texts.tax_number", "field": "company_tax_id"},
        {"label": "texts.vat_id", "field": "company_vat_id"},
        {"label": "texts.registration_number", "field": "company_registration_number"},
    ],
    "contact": ["company_email", "company_phone", "company_website"],
}
_SUPPLY_DATE: Final = {"label": "texts.supply_date", "field": "delivery_date", "kind": "date"}
_DUE_DATE: Final = {"label": "texts.due_date", "field": "due_date", "kind": "date"}
_SOURCE: Final = {"label": "texts.source_reference", "field": "source_reference"}
_EXCHANGE_RATE: Final = {
    "label": "texts.exchange_rate",
    "field": "exchange_rate",
    "kind": "exchange_rate",
}
_ITEM: Final = {"label": "texts.item", "field": "item"}
_QUANTITY: Final = {"label": "texts.quantity", "field": "qty", "kind": "number", "unit": "uom"}
_UNIT_PRICE: Final = {"label": "texts.unit_price", "field": "rate", "kind": "money"}
_LINE_TAX: Final = {"label": "texts.tax_rate", "field": "tax_rate", "kind": "tax_rate"}
_LINE_AMOUNT: Final = {"label": "texts.line_amount", "field": "amount", "kind": "money"}
_SUBTOTAL: Final = {"label": "texts.subtotal", "field": "subtotal", "kind": "money"}
_TAX: Final = {"label": "texts.tax", "field": "tax_total", "kind": "money"}
_GRAND_TOTAL: Final = {"label": "texts.grand_total", "field": "grand_total", "kind": "money"}
#: The tax in the currency of the ledger, which a country may ask for.
_BASE_TAX: Final = {
    "label": "texts.tax ~ ' (' ~ doc.base_currency ~ ')'",
    "field": "base_tax_total",
    "kind": "base_money",
}
_DISCOUNTED: Final = "doc.discount_total|default(0)|float != 0"
_SUBMITTED: Final = "doc.docstatus|default(0) == 1"
#: A draft has nothing due yet and a cancelled invoice nothing any more.
_STILL_DUE: Final = {
    "label": "texts.still_due",
    "field": "outstanding_amount",
    "kind": "money",
    "when": _SUBMITTED,
}
_REMARKS: Final = {"label": "texts.notes", "field": "remarks"}

SALES_INVOICE_LAYOUT: Final[dict[str, Any]] = {
    "heading": "texts.sales_invoice",
    "company": {"label": "texts.seller", **_COMPANY},
    "party": {
        "label": "texts.customer",
        "field": "customer",
        "address": _PARTY_ADDRESS,
        "fields": [_TAX_NUMBER, _COUNTRY],
    },
    "facts": [
        {"label": "texts.issue_date", "field": "posting_date", "kind": "date"},
        _SUPPLY_DATE,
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
                "label": "texts.discount",
                "field": "discount_percent",
                "kind": "percent",
                "when": _DISCOUNTED,
            },
            _LINE_TAX,
            _LINE_AMOUNT,
        ],
    },
    "taxes": "tax_breakdown",
    "totals": [
        _SUBTOTAL,
        {
            "label": "texts.discount",
            "field": "discount_total",
            "kind": "deduction",
            "when": _DISCOUNTED,
        },
        # What the column of net amounts adds up to.
        {
            "label": "texts.net_total",
            "field": "subtotal",
            "less": "discount_total",
            "kind": "money",
            "when": _DISCOUNTED,
        },
        _TAX,
        _GRAND_TOTAL,
    ],
    "after_totals": [_BASE_TAX, _STILL_DUE],
    "payment": {
        "title": "texts.payment_details",
        "when": _SUBMITTED,
        "fields": [
            {"label": "texts.bank_name", "field": "company_bank_name"},
            {"label": "texts.bank_account_number", "field": "company_bank_account_number"},
            {"label": "texts.iban", "field": "company_bank_iban"},
            {"label": "texts.bic", "field": "company_bank_bic"},
        ],
    },
    "notes": _REMARKS,
}

PURCHASE_INVOICE_LAYOUT: Final[dict[str, Any]] = {
    "heading": "texts.purchase_invoice",
    "subheading": "texts.internal",
    "company": {"label": "texts.buyer", **_COMPANY},
    "party": {
        "label": "texts.supplier",
        "field": "supplier",
        "address": _PARTY_ADDRESS,
        "fields": [_TAX_NUMBER, _COUNTRY],
    },
    "facts": [
        {"label": "texts.posting_date", "field": "posting_date", "kind": "date"},
        _SUPPLY_DATE,
        _DUE_DATE,
        _SOURCE,
        _EXCHANGE_RATE,
        {"label": "texts.status", "field": "status", "kind": "option"},
    ],
    "lines": {
        "field": "lines",
        "columns": [_ITEM, _QUANTITY, _UNIT_PRICE, _LINE_TAX, _LINE_AMOUNT],
    },
    "taxes": "tax_breakdown",
    "totals": [_SUBTOTAL, _TAX, _GRAND_TOTAL],
    "after_totals": [_BASE_TAX, _STILL_DUE],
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
