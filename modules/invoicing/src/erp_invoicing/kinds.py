"""The two invoice documents: their entity keys, tables and source links."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

__all__ = [
    "INVOICE_KINDS",
    "INVOICE_SETTINGS",
    "PURCHASE_INVOICE",
    "PURCHASE_INVOICE_LINE",
    "SALES_INVOICE",
    "SALES_INVOICE_LINE",
    "InvoiceKind",
    "kind_for",
]

#: Entity keys owned by this module.
SALES_INVOICE: Final = "invoicing.SalesInvoice"
SALES_INVOICE_LINE: Final = "invoicing.SalesInvoiceLine"
PURCHASE_INVOICE: Final = "invoicing.PurchaseInvoice"
PURCHASE_INVOICE_LINE: Final = "invoicing.PurchaseInvoiceLine"
INVOICE_SETTINGS: Final = "invoicing.InvoiceSettings"


@dataclass(frozen=True, slots=True)
class InvoiceKind:
    """How one invoice entity maps to its tables and account column."""

    entity: str
    parent_table: str
    line_table: str
    party_field: str
    party_id_field: str
    party_type: str
    line_account_field: str
    header_sources: tuple[str, ...]
    line_sources: tuple[str, ...]
    receivable: bool
    #: Whether lines have a discount (purchase orders have none to bill).
    discounts: bool


#: The two invoice documents and where their rows live.
INVOICE_KINDS: Final = {
    SALES_INVOICE: InvoiceKind(
        entity=SALES_INVOICE,
        parent_table="invoicing.sales_invoice",
        line_table="invoicing.sales_invoice_line",
        party_field="customer",
        party_id_field="customer_id",
        party_type="Customer",
        line_account_field="income_account",
        header_sources=("sales_order", "delivery_note"),
        line_sources=("sales_order_line", "delivery_note_line"),
        receivable=True,
        discounts=True,
    ),
    PURCHASE_INVOICE: InvoiceKind(
        entity=PURCHASE_INVOICE,
        parent_table="invoicing.purchase_invoice",
        line_table="invoicing.purchase_invoice_line",
        party_field="supplier",
        party_id_field="supplier_id",
        party_type="Supplier",
        line_account_field="expense_account",
        header_sources=("purchase_order", "purchase_receipt"),
        line_sources=("purchase_order_line", "purchase_receipt_line"),
        receivable=False,
        discounts=False,
    ),
}


def kind_for(entity: str) -> InvoiceKind:
    """The mapping for ``entity`` (``KeyError`` is a wiring bug)."""
    return INVOICE_KINDS[entity]
