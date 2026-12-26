"""Public invoicing services for payments (issue #61, ``ARCHITECTURE.md`` §10.7).

The optional ``payments`` module allocates money against invoices but
never imports ``erp_invoicing`` and never writes the invoice tables
directly. ``invoicing.invoices`` is the seam:

- :meth:`InvoiceService.lock_invoices` loads and locks invoice rows in a
  deterministic order, so concurrent payments against one invoice
  serialize instead of both consuming the same outstanding amount;
- :meth:`InvoiceService.party_ledger` returns the account and base amount
  of the invoice's original party posting, so a payment settles exactly
  the receivable/payable the invoice created (even after a settings
  change);
- :meth:`InvoiceService.base_currency`, :meth:`currency_info` and
  :meth:`quote_rate` expose the ledger base and the optional master-data
  rounding/rate rules, so payments do not need a second currency copy;
- :meth:`InvoiceService.apply_allocations` maintains the server-managed
  ``outstanding_amount`` and status, and restores them on cancellation.

Everything runs on the request transaction and never commits, so a
refused payment leaves no trace. All amounts are
:class:`~decimal.Decimal`; every query is tenant-scoped so a foreign
invoice reads as unknown, never as forbidden.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

import asyncpg
from erp_core import errors
from erp_core.sdk import NOW, update

from erp_invoicing.accounts import accounts_service
from erp_invoicing.currency import base_currency, currency_info, quote_rate
from erp_invoicing.documents import INVOICE_WRITE_TABLES
from erp_invoicing.kinds import PURCHASE_INVOICE, SALES_INVOICE
from erp_invoicing.ledger_currency import book_base_currency
from erp_invoicing.money import to_decimal

__all__ = [
    "INVOICE_SERVICE",
    "PAID",
    "PARTIALLY_PAID",
    "UNPAID",
    "InvoiceService",
    "invoice_status",
]

#: Service name payments ask the registry for (``ARCHITECTURE.md`` §10.7).
INVOICE_SERVICE: Final = "invoicing.invoices"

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


def _decorate(entity: str, row: Mapping[str, Any]) -> dict[str, Any]:
    """Add the derived payment-facing fields to one invoice row."""
    data = dict(row)
    return {
        **data,
        "entity": entity,
        "party": _party(entity, data),
        "party_id": _party_id(entity, data),
    }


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
    """The ``invoicing.invoices`` facade payments consume."""

    async def base_currency(
        self,
        connection: asyncpg.Connection,
        *,
        tenant_id: UUID,
        services: Any = None,
        features: Any = None,
    ) -> str:
        """The effective ledger base currency (settings > country pack > USD)."""
        return await base_currency(
            connection, tenant_id=tenant_id, services=services, features=features
        )

    async def book_base_currency(
        self,
        connection: asyncpg.Connection,
        *,
        tenant_id: UUID,
        services: Any = None,
        features: Any = None,
        only_chosen: bool = False,
    ) -> str:
        """The base currency to post in: it cannot change until the transaction ends.

        Pass ``only_chosen`` when the posting shows no base currency: the
        bare default is then not stored as if somebody had chosen it.
        """
        return await book_base_currency(
            connection,
            tenant_id=tenant_id,
            services=services,
            features=features,
            only_chosen=only_chosen,
        )

    async def currency_info(
        self,
        connection: asyncpg.Connection,
        *,
        tenant_id: UUID,
        features: Any,
        code: str,
        services: Any = None,
    ) -> tuple[int, str] | None:
        """One currency's ``(decimal_places, rounding)`` when master data resolves it."""
        return await currency_info(
            connection, tenant_id=tenant_id, features=features, code=code, services=services
        )

    async def quote_rate(
        self,
        connection: asyncpg.Connection,
        *,
        tenant_id: UUID,
        features: Any,
        from_code: str,
        to_code: str,
        on_date: date,
        services: Any = None,
    ) -> Decimal | None:
        """Latest stored quote converting ``from_code`` to ``to_code``."""
        return await quote_rate(
            connection,
            tenant_id=tenant_id,
            features=features,
            from_code=from_code,
            to_code=to_code,
            on_date=on_date,
            services=services,
        )

    async def party_ledger(
        self,
        connection: asyncpg.Connection,
        *,
        tenant_id: UUID,
        entity: str,
        invoice_id: UUID,
        services: Any = None,
    ) -> dict[str, Any]:
        """The invoice's original party posting: account and base amount.

        Read from the invoice's first non-reversal ledger row with a party,
        so a payment credits exactly the receivable/payable the invoice
        created even when the tenant changed its settings afterwards. The
        base amount is the absolute debit/credit of that leg.
        """
        posted = await accounts_service(services).party_posting(
            connection, tenant_id=tenant_id, source_entity=entity, source_id=invoice_id
        )
        if posted is None:
            raise errors.IntegrationError(
                f"{entity} {invoice_id} has no party ledger entry to settle"
            )
        base_amount = abs(to_decimal(posted.debit) - to_decimal(posted.credit))
        return {"account": UUID(str(posted.account)), "base_amount": base_amount}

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
                " ORDER BY id FOR NO KEY UPDATE",
                tenant_id,
                ids,
            )
            for row in rows:
                data = _decorate(entity, row)
                loaded[(entity, UUID(str(data["id"])))] = data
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
                    field_errors=[
                        {
                            "field": "allocations",
                            "code": "invoicing.error.allocation_not_positive",
                            "message": "must be greater than zero",
                        }
                    ],
                    code="invoicing.error.allocation_not_positive",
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
                                "code": "invoicing.error.outstanding_exceeds_total",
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
                                "code": "invoicing.error.allocation_exceeds_outstanding",
                                "message": "allocated more than the invoice outstanding amount",
                            }
                        ],
                    )
            status = invoice_status(grand_total, new_outstanding)
            await update(
                connection,
                INVOICE_WRITE_TABLES[INVOICE_TABLES[entity]],
                invoice_id,
                {"outstanding_amount": new_outstanding, "status": status, "modified_at": NOW},
                tenant_id=tenant_id,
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
