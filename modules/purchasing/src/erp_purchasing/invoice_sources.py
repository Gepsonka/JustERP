"""The ``purchasing.invoice_sources`` service: orders and receipts as invoice sources.

Invoicing drafts purchase invoices from submitted purchase orders and
receipts and caps every invoice line by the quantity its source line still
has open (issue #60). It reads the source rows through this service
instead of querying ``purchasing`` tables (issue #348): headers
(submitted? which order does a receipt fulfil? its currency), lines by id
or by document (optionally locked ``FOR UPDATE``, in id order, so two
concurrent invoices serialize), which receipt lines fulfil given order
lines, and the suppliers' display names. Invoicing keeps its own billed
quantities.

The levels are ``order`` (Purchase Order) and ``document`` (Purchase
Receipt); a document line's ``order_line`` is the order line it receives.
A receipt carries no currency of its own (``currency_code`` is ``None``).

An **internal** service: it backs the conversion and the submit-time
over-billing check, never returns records to a user (the conversion reads
the source document itself through the document API with the caller's
permissions), so it applies no record rules or field permissions.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Final, Literal
from uuid import UUID

from erp_core import errors
from erp_core.line_amounts import LineAmounts

from erp_purchasing.approval import approved_states

if TYPE_CHECKING:
    import asyncpg

__all__ = [
    "INVOICE_SOURCES_SERVICE",
    "InvoiceSourcesService",
    "SourceHeader",
    "SourceLevel",
    "SourceLine",
]

#: Service (and feature) name Invoicing asks the registry for.
INVOICE_SOURCES_SERVICE: Final = "purchasing.invoice_sources"

#: ``order``: Purchase Order; ``document``: Purchase Receipt.
SourceLevel = Literal["order", "document"]


@dataclass(frozen=True, slots=True)
class SourceHeader:
    """A live source document's state: workflow, the order it fulfils, its currency."""

    id: UUID
    docstatus: int
    order: UUID | None
    currency_code: str | None


@dataclass(frozen=True, slots=True)
class SourceLine:
    """One live source line.

    ``amounts`` is what a document line was priced at, when the document has
    totals of its own; without them, the line is worth its share of the order
    line. ``order_line`` is set on document lines that deliver one.
    """

    id: UUID
    parent_id: UUID
    item: UUID
    qty: Decimal
    rate: Decimal | None
    discount_percent: Decimal | None
    tax_rate: Decimal | None
    amounts: LineAmounts | None
    order_line: UUID | None


def _decimal(value: object) -> Decimal | None:
    return Decimal(str(value)) if value is not None else None


def _uuid(value: object, *, field: str) -> UUID | None:
    """Parse a stored text link; a malformed one is a 400 naming ``field``."""
    if value is None or value == "":
        return None
    try:
        return UUID(str(value))
    except (ValueError, TypeError, AttributeError) as exc:
        raise errors.ValidationError(
            f"Invalid source reference {value!r}",
            field_errors=[{"field": field, "message": "is not a valid id"}],
        ) from exc


def _header(row: Any, *, order_column: str | None) -> SourceHeader:
    return SourceHeader(
        id=UUID(str(row["id"])),
        docstatus=int(row["docstatus"]),
        order=_uuid(row[order_column], field=order_column) if order_column is not None else None,
        currency_code=str(row["currency_code"]) if row["currency_code"] is not None else None,
    )


def _line(row: Any) -> SourceLine:
    return SourceLine(
        id=UUID(str(row["id"])),
        parent_id=UUID(str(row["parent_id"])),
        item=UUID(str(row["item"])),
        qty=Decimal(str(row["qty"])),
        rate=_decimal(row["rate"]),
        discount_percent=None,  # purchase lines have no discount
        tax_rate=_decimal(row["tax_rate"]),
        amounts=None,  # a receipt has no totals
        order_line=_uuid(row["order_line"], field="purchase_order_line"),
    )


def _ids(values: Iterable[object]) -> list[UUID]:
    return sorted({UUID(str(value)) for value in values if value is not None})


class InvoiceSourcesService:
    """Registry service behind ``purchasing.invoice_sources`` (internal, see the module doc)."""

    async def headers(
        self,
        connection: asyncpg.Connection,
        *,
        tenant_id: UUID,
        level: SourceLevel,
        ids: Iterable[object],
    ) -> dict[UUID, SourceHeader]:
        """The live headers among ``ids`` (unknown or deleted ids are absent)."""
        wanted = _ids(ids)
        if not wanted:
            return {}
        if level == "order":
            rows = await connection.fetch(
                # An order that never got its approval is not submitted to its readers.
                "SELECT id, CASE WHEN docstatus = 1"
                " AND COALESCE(workflow_state, '') <> ALL($3::text[])"
                " THEN 0 ELSE docstatus END AS docstatus, currency_code"
                " FROM purchasing.purchase_order"
                " WHERE tenant_id = $1 AND id = ANY($2::uuid[]) AND deleted_at IS NULL",
                tenant_id,
                wanted,
                sorted(await approved_states(connection, tenant_id=tenant_id)),
            )
            return {UUID(str(r["id"])): _header(r, order_column=None) for r in rows}
        rows = await connection.fetch(
            "SELECT id, docstatus, NULL::text AS currency_code, purchase_order"
            " FROM purchasing.purchase_receipt"
            " WHERE tenant_id = $1 AND id = ANY($2::uuid[]) AND deleted_at IS NULL",
            tenant_id,
            wanted,
        )
        return {UUID(str(r["id"])): _header(r, order_column="purchase_order") for r in rows}

    async def lines(
        self,
        connection: asyncpg.Connection,
        *,
        tenant_id: UUID,
        level: SourceLevel,
        ids: Iterable[object],
    ) -> dict[UUID, SourceLine]:
        """The live lines among ``ids``, keyed by id."""
        wanted = _ids(ids)
        if not wanted:
            return {}
        if level == "order":
            rows = await connection.fetch(
                "SELECT id, parent_id, item, qty, rate, tax_rate, NULL::text AS order_line"
                " FROM purchasing.purchase_order_line"
                " WHERE tenant_id = $1 AND id = ANY($2::uuid[]) AND deleted_at IS NULL",
                tenant_id,
                wanted,
            )
        else:
            rows = await connection.fetch(
                "SELECT id, parent_id, item, qty, rate, NULL::numeric AS tax_rate,"
                " purchase_order_line::text AS order_line FROM purchasing.purchase_receipt_line"
                " WHERE tenant_id = $1 AND id = ANY($2::uuid[]) AND deleted_at IS NULL",
                tenant_id,
                wanted,
            )
        return {UUID(str(row["id"])): _line(row) for row in rows}

    async def lines_of(
        self,
        connection: asyncpg.Connection,
        *,
        tenant_id: UUID,
        level: SourceLevel,
        parent_id: UUID,
    ) -> list[SourceLine]:
        """The live lines of one document, in their stored order."""
        if level == "order":
            rows = await connection.fetch(
                "SELECT id, parent_id, item, qty, rate, tax_rate, NULL::text AS order_line"
                " FROM purchasing.purchase_order_line"
                " WHERE tenant_id = $1 AND parent_id = $2 AND parent_field = 'lines'"
                " AND deleted_at IS NULL ORDER BY idx ASC, id ASC",
                tenant_id,
                parent_id,
            )
        else:
            rows = await connection.fetch(
                "SELECT id, parent_id, item, qty, rate, NULL::numeric AS tax_rate,"
                " purchase_order_line::text AS order_line FROM purchasing.purchase_receipt_line"
                " WHERE tenant_id = $1 AND parent_id = $2 AND parent_field = 'lines'"
                " AND deleted_at IS NULL ORDER BY idx ASC, id ASC",
                tenant_id,
                parent_id,
            )
        return [_line(row) for row in rows]

    async def lock_lines(
        self,
        connection: asyncpg.Connection,
        *,
        tenant_id: UUID,
        level: SourceLevel,
        ids: Iterable[object],
    ) -> None:
        """Lock lines ``FOR UPDATE`` in id order (serializes concurrent invoice submits)."""
        wanted = _ids(ids)
        if not wanted:
            return
        if level == "order":
            await connection.fetch(
                "SELECT id FROM purchasing.purchase_order_line"
                " WHERE tenant_id = $1 AND id = ANY($2::uuid[]) ORDER BY id FOR UPDATE",
                tenant_id,
                wanted,
            )
            return
        await connection.fetch(
            "SELECT id FROM purchasing.purchase_receipt_line"
            " WHERE tenant_id = $1 AND id = ANY($2::uuid[]) ORDER BY id FOR UPDATE",
            tenant_id,
            wanted,
        )

    async def document_lines_for(
        self, connection: asyncpg.Connection, *, tenant_id: UUID, order_line_ids: Iterable[object]
    ) -> dict[UUID, UUID]:
        """Live receipt lines that receive ``order_line_ids``: document line → order line."""
        wanted = [str(value) for value in _ids(order_line_ids)]
        if not wanted:
            return {}
        rows = await connection.fetch(
            "SELECT id, purchase_order_line::text AS order_line"
            " FROM purchasing.purchase_receipt_line"
            " WHERE tenant_id = $1 AND purchase_order_line::text = ANY($2::text[])"
            " AND deleted_at IS NULL",
            tenant_id,
            wanted,
        )
        return {UUID(str(row["id"])): UUID(str(row["order_line"])) for row in rows}

    async def party_names(
        self,
        connection: asyncpg.Connection,
        *,
        tenant_id: UUID,
        ids: Iterable[object],
        services: Any = None,
    ) -> dict[UUID, str]:
        """Supplier display names (this module's own suppliers; ``services`` is unused)."""
        # Kept for parity with sales.invoice_sources (Invoicing passes it to both);
        # suppliers are this module's own rows, so no other service is needed.
        del services
        wanted = _ids(ids)
        if not wanted:
            return {}
        rows = await connection.fetch(
            "SELECT id, supplier_name FROM purchasing.supplier"
            " WHERE tenant_id = $1 AND id = ANY($2::uuid[]) AND deleted_at IS NULL",
            tenant_id,
            wanted,
        )
        return {UUID(str(row["id"])): str(row["supplier_name"]) for row in rows}
