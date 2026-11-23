"""Public invoicing services for payments (issue #61, ``ARCHITECTURE.md`` §10.7).

The optional ``payments`` module allocates money against invoices but
never imports ``erp_invoicing`` and never writes the invoice tables
directly. ``invoicing.invoices`` is the seam: it loads and locks invoice
rows, reports the tenant's base currency, and maintains the
server-managed ``outstanding_amount`` and status when a payment is
submitted or cancelled. Everything runs on the request transaction and
never commits, so a refused payment leaves no trace.

All amounts are :class:`~decimal.Decimal`; every query is tenant-scoped
so a foreign invoice reads as unknown, never as forbidden.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

import asyncpg
from erp_core import errors

from erp_invoicing.documents import (
    PURCHASE_INVOICE,
    SALES_INVOICE,
)
from erp_invoicing.money import to_decimal

__all__ = [
    "ALLOCATION_SERVICE",
    "INVOICE_SERVICE",
    "PAID",
    "PARTIALLY_PAID",
    "UNPAID",
    "InvoiceService",
]

#: Service name payments ask the registry for (``ARCHITECTURE.md`` §10.7).
INVOICE_SERVICE: Final = "invoicing.invoices"
#: Alias used by the posting guide and by callers that name the operation.
ALLOCATION_SERVICE: Final = INVOICE_SERVICE

PAID: Final = "Paid"
PARTIALLY_PAID: Final = "Partially Paid"
UNPAID: Final = "Unpaid"

#: Invoice entities whose outstanding amount payments may maintain.
INVOICE_TABLES: Final = {
    SALES_INVOICE: "invoicing.sales_invoice",
    PURCHASE_INVOICE: "invoicing.purchase_invoice",
}


def _party(entity: str, row: Mapping[str, Any]) -> str:
    """The invoice party display name (customer or supplier)."""
    return str(row["customer"] if entity == SALES_INVOICE else row["supplier"])


def _party_id(entity: str, row: Mapping[str, Any]) -> str | None:
    """The optional source party id stored on the invoice."""
    value = row["customer_id"] if entity == SALES_INVOICE else row["supplier_id"]
    return str(value) if value is not None else None


def invoice_status(grand_total: Decimal, outstanding: Decimal) -> str:
    """Status for a submitted invoice after its outstanding amount moved.

    ``Paid`` is zero outstanding, ``Partially Paid`` sits between zero
    and the total, and ``Unpaid`` is the full total. The values are the
    same strings the invoice metadata select carries.
    """
    if outstanding == 0:
        return PAID
    if outstanding == grand_total:
        return UNPAID
    return PARTIALLY_PAID


class InvoiceService:
    """The ``invoicing.invoices`` facade payments consume.

    Every method takes the caller's connection and ``tenant_id``; none
    opens its own transaction or commits. ``lock_invoices`` serializes
    concurrent payments against the same invoice by holding ``FOR
    UPDATE`` locks for the rest of the request transaction.
    """

    async def base_currency(self, connection: asyncpg.Connection, *, tenant_id: UUID) -> str:
        """The ledger base currency from Invoice Settings (default USD)."""
        from erp_invoicing.currency import base_currency

        return await base_currency(connection, tenant_id=tenant_id)

    async def load_invoice(
        self,
        connection: asyncpg.Connection,
        *,
        tenant_id: UUID,
        entity: str,
        invoice_id: UUID,
    ) -> dict[str, Any]:
        """Load one invoice tenant-scoped, without locking it."""
        table = INVOICE_TABLES.get(entity)
        if table is None:
            raise errors.ValidationError(
                f"Unknown invoice entity {entity!r}",
                field_errors=[
                    {"field": "invoice", "message": "must be a sales or purchase invoice"}
                ],
            )
        row = await connection.fetchrow(
            f"SELECT * FROM {table} WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
            invoice_id,
            tenant_id,
        )
        if row is None:
            raise errors.NotFound(f"Unknown {entity} document {invoice_id}")
        data = dict(row)
        return {
            **data,
            "entity": entity,
            "party": _party(entity, data),
            "party_id": _party_id(entity, data),
        }

    async def party_account(
        self,
        connection: asyncpg.Connection,
        *,
        tenant_id: UUID,
        entity: str,
        invoice_id: UUID,
    ) -> UUID:
        """The account the invoice posted its party leg to.

        Read from the invoice's original ledger row, so a payment credits
        exactly the receivable/payable the invoice debited even when the
        tenant changed its settings afterwards. A submitted invoice always
        has that row; a missing one is a wiring error.
        """
        account = await connection.fetchval(
            "SELECT account FROM accounting.gl_entry"
            " WHERE tenant_id = $1 AND source_entity = $2 AND source_id = $3"
            " AND is_reversal = false AND party_type IS NOT NULL"
            " ORDER BY created_at, id LIMIT 1",
            tenant_id,
            entity,
            invoice_id,
        )
        if account is None:
            raise errors.IntegrationError(
                f"{entity} {invoice_id} has no party ledger entry to settle"
            )
        return UUID(str(account))

    async def lock_invoices(
        self,
        connection: asyncpg.Connection,
        *,
        tenant_id: UUID,
        invoices: Sequence[tuple[str, UUID]],
    ) -> dict[tuple[str, UUID], dict[str, Any]]:
        """Lock and load every named invoice in deterministic id order.

        Rows are locked per entity in id order, so two concurrent
        payments naming the same invoices always acquire locks in the
        same sequence and cannot deadlock. Unknown, deleted or foreign
        invoices are reported as not found together with the offending
        pair.
        """
        wanted: dict[str, list[UUID]] = {}
        for entity, invoice_id in invoices:
            if entity not in INVOICE_TABLES:
                raise errors.ValidationError(
                    f"Unknown invoice entity {entity!r}",
                    field_errors=[
                        {"field": "invoice", "message": "must be a sales or purchase invoice"}
                    ],
                )
            wanted.setdefault(entity, []).append(invoice_id)
        loaded: dict[tuple[str, UUID], dict[str, Any]] = {}
        for entity in sorted(wanted):
            ids = sorted(set(wanted[entity]))
            rows = await connection.fetch(
                f"SELECT * FROM {INVOICE_TABLES[entity]}"
                " WHERE tenant_id = $1 AND id = ANY($2::uuid[]) AND deleted_at IS NULL"
                " ORDER BY id FOR UPDATE",
                tenant_id,
                ids,
            )
            for row in rows:
                data = dict(row)
                loaded[(entity, UUID(str(data["id"])))] = {
                    **data,
                    "entity": entity,
                    "party": _party(entity, data),
                    "party_id": _party_id(entity, data),
                }
        missing = [
            f"{entity} {invoice_id}"
            for entity, invoice_id in invoices
            if (entity, invoice_id) not in loaded
        ]
        if missing:
            raise errors.NotFound("Unknown invoice(s) in this tenant: " + ", ".join(missing))
        return loaded

    async def apply_allocations(
        self,
        connection: asyncpg.Connection,
        *,
        tenant_id: UUID,
        allocations: Sequence[Mapping[str, Any]],
        reverse: bool = False,
    ) -> list[dict[str, Any]]:
        """Move invoice outstanding amounts for one payment (submit/cancel).

        ``allocations`` entries carry ``invoice_entity``, ``invoice`` and
        ``amount`` (always positive). Locks every invoice, refuses a
        draft/cancelled invoice, an over-allocation, a negative
        outstanding or a reversal past the invoice total, then stores the
        new outstanding amount and status. The caller posts the ledger in
        the same transaction; a later failure rolls these updates back.
        """
        if not allocations:
            return []
        pairs = [(str(item["invoice_entity"]), UUID(str(item["invoice"]))) for item in allocations]
        rows = await self.lock_invoices(connection, tenant_id=tenant_id, invoices=pairs)
        results: list[dict[str, Any]] = []
        seen: set[tuple[str, UUID]] = set()
        for item in allocations:
            entity = str(item["invoice_entity"])
            invoice_id = UUID(str(item["invoice"]))
            key = (entity, invoice_id)
            if key in seen:
                raise errors.ValidationError(
                    "Invalid payment: an invoice is allocated twice",
                    field_errors=[
                        {"field": "allocations", "message": "each invoice may appear once"}
                    ],
                )
            seen.add(key)
            amount = to_decimal(item.get("amount"))
            if amount <= 0:
                raise errors.ValidationError(
                    "Invalid payment: allocated amounts must be greater than zero",
                    field_errors=[{"field": "allocations", "message": "must be greater than zero"}],
                )
            row = rows[key]
            docstatus = int(row["docstatus"])
            if docstatus != 1:
                raise errors.ValidationError(
                    f"Invalid payment: {row['name']} is not a submitted invoice",
                    field_errors=[
                        {
                            "field": "allocations",
                            "message": "only submitted invoices can receive payments",
                        }
                    ],
                )
            grand_total = to_decimal(row["grand_total"])
            outstanding = to_decimal(row["outstanding_amount"])
            if reverse:
                new_outstanding = outstanding + amount
                if new_outstanding > grand_total:
                    raise errors.ValidationError(
                        f"Invalid payment: cancelling would over-restore {row['name']}",
                        field_errors=[
                            {
                                "field": "allocations",
                                "message": "the invoice outstanding amount cannot exceed its total",
                            }
                        ],
                    )
            else:
                new_outstanding = outstanding - amount
                if new_outstanding < 0:
                    raise errors.ValidationError(
                        f"Invalid payment: {row['name']} is only {outstanding} outstanding",
                        field_errors=[
                            {
                                "field": "allocations",
                                "message": "allocated more than the invoice outstanding amount",
                            }
                        ],
                    )
            status = invoice_status(grand_total, new_outstanding)
            await connection.execute(
                f"UPDATE {INVOICE_TABLES[entity]}"
                " SET outstanding_amount = $1, status = $2, modified_at = now()"
                " WHERE id = $3 AND tenant_id = $4",
                new_outstanding,
                status,
                invoice_id,
                tenant_id,
            )
            results.append(
                {
                    "invoice_entity": entity,
                    "invoice": invoice_id,
                    "invoice_name": str(row["name"]),
                    "outstanding_amount": new_outstanding,
                    "status": status,
                }
            )
        return results
