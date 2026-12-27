"""Invoicing's tax-engine adapter (issue #63).

The module never imports a country pack. It asks the kernel tax engine for
the tenant's selected provider and stores the validated breakdown in the
invoice's tax child table. Draft writes always recompute; a submitted
invoice keeps its stored tax rows, so a later rate change (or provider
change) never rewrites history.

The tax rows are the single source of truth for both the document and the
ledger: posting reads the same rows the API returns, so the voucher's tax
legs always equal the tax breakdown the user sees.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal, InvalidOperation
from typing import Any, Final, Protocol
from uuid import UUID

import asyncpg
from erp_core.sdk import Table, delete_where, insert_many
from erp_core.tax import TaxTotal

from erp_invoicing.money import to_decimal

__all__ = [
    "PURCHASE_INVOICE_TAX",
    "SALES_INVOICE_TAX",
    "TAX_CHILD_FIELD",
    "TaxRow",
    "load_tax_lines",
    "optional_rate",
    "store_tax_lines",
]

SALES_INVOICE_TAX: Final = "invoicing.sales_invoice_tax"
PURCHASE_INVOICE_TAX: Final = "invoicing.purchase_invoice_tax"

#: Parent field name the child rows are linked through.
TAX_CHILD_FIELD: Final = "tax_breakdown"

_TAX_COLUMNS: Final = (
    "parent_id",
    "parent_field",
    "idx",
    "tax_code",
    "tax_category",
    "rate",
    "taxable_base",
    "tax_amount",
    "reverse_charge",
    "exemption_reason",
    "tax_account",
    "base_tax_amount",
    "version",
    "modified_at",
)
_TAX_TABLES: Final = {
    name: Table(name, columns=_TAX_COLUMNS) for name in (SALES_INVOICE_TAX, PURCHASE_INVOICE_TAX)
}


class _InvoiceKind(Protocol):
    """The two attributes this adapter needs from an invoice kind."""

    @property
    def receivable(self) -> bool: ...


class TaxRow(dict[str, Any]):
    """One stored tax row (a plain mapping with typed convenience reads)."""

    @property
    def tax_code(self) -> str:
        """The row's tax code."""
        return str(self["tax_code"])

    @property
    def tax_amount(self) -> Decimal:
        """The row's tax amount as a Decimal."""
        return to_decimal(self.get("tax_amount"))


def optional_rate(value: object) -> Decimal | None:
    """An explicit line rate, or ``None`` when the field is blank/absent."""
    if value is None:
        return None
    if isinstance(value, str) and value.strip() == "":
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None


def tax_table(kind: _InvoiceKind) -> str:
    return SALES_INVOICE_TAX if kind.receivable else PURCHASE_INVOICE_TAX


def tax_write_table(kind: _InvoiceKind) -> Table:
    """The write-layer :class:`Table` of the invoice's tax child rows."""
    return _TAX_TABLES[tax_table(kind)]


async def load_tax_lines(
    connection: asyncpg.Connection, *, tenant_id: UUID, kind: _InvoiceKind, invoice_id: UUID
) -> list[TaxRow]:
    """Load the invoice's stored tax rows in stable code order."""
    rows = await connection.fetch(
        f"SELECT * FROM {tax_table(kind)}"
        " WHERE tenant_id = $1 AND parent_id = $2 AND parent_field = $3"
        " AND deleted_at IS NULL ORDER BY idx ASC, id ASC",
        tenant_id,
        invoice_id,
        TAX_CHILD_FIELD,
    )
    return [TaxRow(dict(row)) for row in rows]


async def store_tax_lines(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    kind: _InvoiceKind,
    invoice_id: UUID,
    totals: Sequence[TaxTotal],
) -> None:
    """Replace the draft's tax rows with one row per distinct tax code.

    ``totals`` are :class:`erp_core.tax.TaxTotal` entries from a validated
    breakdown. Deleting first keeps draft recomputation idempotent; the
    caller only runs this on a draft (submitted documents are frozen).
    """
    table = tax_write_table(kind)
    await delete_where(
        connection,
        table,
        {"parent_id": invoice_id, "parent_field": TAX_CHILD_FIELD},
        tenant_id=tenant_id,
    )
    await insert_many(
        connection,
        table,
        [
            {
                "parent_id": invoice_id,
                "parent_field": TAX_CHILD_FIELD,
                "idx": index,
                "tax_code": total.tax_code,
                "tax_category": total.tax_category,
                "rate": total.rate,
                "taxable_base": total.taxable_base,
                "tax_amount": total.tax_amount,
                "reverse_charge": total.reverse_charge,
                "exemption_reason": total.exemption_reason,
            }
            for index, total in enumerate(totals)
        ],
        tenant_id=tenant_id,
    )
