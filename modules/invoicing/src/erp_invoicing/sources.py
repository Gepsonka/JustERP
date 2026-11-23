"""Invoice sources: order/delivery conversions and over-billing guards.

Sales and purchase invoices may be created from a submitted order or a
delivery/receipt, entirely or partially. Nothing may be invoiced twice:
every invoice line that carries a source line id counts against that
source line's quantity, and a line that names only a delivery/receipt
line counts against the order line that line delivers/receives too
(the order quantity is derived server-side, never trusted from the
stored data). The open remainder is the source quantity minus the
quantity billed by every non-cancelled invoice (drafts allocate,
cancelled invoices free their quantities) minus what this invoice adds.
The check runs at submit time, locks the source rows first so two
concurrent invoices cannot both bill the same remainder, and refuses a
total above the source quantity with a clear error.

One :class:`SourceSpec` describes each of the four sources (sales
order/delivery, purchase order/receipt), so the open-line queries, the
over-billing validation and the conversion headers share one
implementation and one test matrix. Sales, Purchasing and Inventory are
optional feature dependencies (``ARCHITECTURE.md`` §9.12): the
schema-qualified SQL here only runs when the provider feature is
available, and nothing imports another module's Python package.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Final, Literal
from uuid import UUID

import asyncpg
from erp_core import errors

from erp_invoicing.documents import (
    INVOICE_KINDS,
    PURCHASE_INVOICE,
    SALES_INVOICE,
    InvoiceKind,
)
from erp_invoicing.money import to_decimal

__all__ = [
    "CUSTOMER",
    "ITEM",
    "PURCHASE_ORDER",
    "PURCHASE_RECEIPT",
    "SALES_DELIVERY_NOTE",
    "SALES_ORDER",
    "SOURCES",
    "SUPPLIER",
    "DocumentLevel",
    "SourceSpec",
    "item_names",
    "open_lines",
    "parse_id",
    "party_name",
    "select_open_lines",
    "source_for",
]

SALES_ORDER: Final = "sales.SalesOrder"
SALES_DELIVERY_NOTE: Final = "sales.DeliveryNote"
PURCHASE_ORDER: Final = "purchasing.PurchaseOrder"
PURCHASE_RECEIPT: Final = "purchasing.PurchaseReceipt"
CUSTOMER: Final = "crm.Customer"
SUPPLIER: Final = "purchasing.Supplier"
ITEM: Final = "inventory.Item"

#: Whether a source is invoiced from its order lines or from a document.
SourceLevel = Literal["order", "document"]


@dataclass(frozen=True, slots=True)
class DocumentLevel:
    """The delivery/receipt level of a source: its header and line tables."""

    label: str
    table: str
    line_table: str
    order_column: str
    header_field: str
    line_field: str
    link_column: str
    link_cast: str
    order_line_join: str

    def link(self, alias: str) -> str:
        """SQL for a document line's order-line link, cast to text."""
        return f"{alias}.{self.link_column}{self.link_cast}"


@dataclass(frozen=True, slots=True)
class SourceSpec:
    """One source document kind and its two invoicing levels.

    ``level`` is ``order`` (invoice directly from the order lines) or
    ``document`` (invoice from a delivery/receipt, whose lines link the
    order lines they fulfil). ``billing_spec`` is the document-level spec
    of the same invoice kind, which carries the SQL that derives an
    invoice line's order line: its own order link when present, otherwise
    the link of the delivery/receipt line it names. Every query uses that
    one expression, so a hand-built delivery-only line can never escape
    the order-line cap.
    """

    name: str
    invoice_kind: InvoiceKind
    feature: str
    module_label: str
    source_key: str
    party_entity: str
    party_field: str
    party_id_field: str
    date_field: str
    level: SourceLevel
    order_label: str
    order_table: str
    order_line_table: str
    order_header_field: str
    order_line_field: str
    document: DocumentLevel | None = None

    @property
    def document_level(self) -> bool:
        """Whether this source is a delivery/receipt (two levels)."""
        return self.level == "document"

    @property
    def billing_spec(self) -> SourceSpec:
        """The document-level spec whose SQL derives the effective order line.

        Order-level conversion specs have no delivery/receipt header, so
        the open-line and billing queries borrow the sibling document
        spec of the same invoice kind; a document spec is its own.
        """
        if self.document is not None:
            return self
        return SOURCES[_DOCUMENT_SOURCE[self.invoice_kind.entity]]

    def effective_order_expr(self, *, invoice_alias: str = "il", doc_alias: str = "dl") -> str:
        """SQL for an invoice line's effective order line (derived, not stored)."""
        document = self.document
        if document is None:
            return f"{invoice_alias}.{self.order_line_field}"
        return f"COALESCE({invoice_alias}.{self.order_line_field}, {document.link(doc_alias)})"

    def document_join(self, *, invoice_alias: str = "il", doc_alias: str = "dl") -> str:
        """LEFT JOIN an invoice line to its delivery/receipt line (when applicable)."""
        document = self.document
        if document is None:
            return ""
        return (
            f" LEFT JOIN {document.line_table} {doc_alias}"
            f" ON {doc_alias}.id::text = {invoice_alias}.{document.line_field}"
            f" AND {doc_alias}.tenant_id = {invoice_alias}.tenant_id"
            f" AND {doc_alias}.deleted_at IS NULL"
        )

    def billed_order_sql(self, *, correlation: str) -> str:
        """Correlated subquery: quantity billed on one order line by other invoices."""
        order_expr = self.effective_order_expr()
        return (
            " COALESCE(("
            f"  SELECT SUM(il.qty) FROM {self.invoice_kind.line_table} il"
            f"  JOIN {self.invoice_kind.parent_table} i"
            "    ON i.id = il.parent_id AND i.tenant_id = il.tenant_id"
            f"  {self.document_join()}"
            "  WHERE il.tenant_id = $1 AND i.docstatus <> 2"
            "  AND il.deleted_at IS NULL AND i.deleted_at IS NULL"
            f"  AND {order_expr} = {correlation}"
            " ), 0)"
        )

    def billed_document_sql(self, *, correlation: str) -> str:
        """Correlated subquery: quantity billed on one delivery/receipt line."""
        document = self.document
        if document is None:
            return " 0"
        return (
            " COALESCE(("
            f"  SELECT SUM(il.qty) FROM {self.invoice_kind.line_table} il"
            f"  JOIN {self.invoice_kind.parent_table} i"
            "    ON i.id = il.parent_id AND i.tenant_id = il.tenant_id"
            "  WHERE il.tenant_id = $1 AND i.docstatus <> 2"
            "  AND il.deleted_at IS NULL AND i.deleted_at IS NULL"
            f"  AND il.{document.line_field} = {correlation}"
            " ), 0)"
        )


_SALES_KIND = INVOICE_KINDS[SALES_INVOICE]
_PURCHASE_KIND = INVOICE_KINDS[PURCHASE_INVOICE]

#: Which document-level spec derives the billing of each invoice kind.
_DOCUMENT_SOURCE: Final = {
    SALES_INVOICE: "delivery-note",
    PURCHASE_INVOICE: "purchase-receipt",
}

#: The four source documents, keyed by their conversion name.
SOURCES: Final = {
    "sales-order": SourceSpec(
        name="sales-order",
        invoice_kind=_SALES_KIND,
        feature="sales.pricing",
        module_label="Sales",
        source_key=SALES_ORDER,
        party_entity=CUSTOMER,
        party_field="customer",
        party_id_field="customer_id",
        date_field="order_date",
        level="order",
        order_label="sales order",
        order_table="sales.sales_order",
        order_line_table="sales.sales_order_line",
        order_header_field="sales_order",
        order_line_field="sales_order_line",
    ),
    "delivery-note": SourceSpec(
        name="delivery-note",
        invoice_kind=_SALES_KIND,
        feature="sales.pricing",
        module_label="Sales",
        source_key=SALES_DELIVERY_NOTE,
        party_entity=CUSTOMER,
        party_field="customer",
        party_id_field="customer_id",
        date_field="posting_date",
        level="document",
        order_label="sales order",
        order_table="sales.sales_order",
        order_line_table="sales.sales_order_line",
        order_header_field="sales_order",
        order_line_field="sales_order_line",
        document=DocumentLevel(
            label="delivery note",
            table="sales.delivery_note",
            line_table="sales.delivery_note_line",
            order_column="sales_order",
            header_field="delivery_note",
            line_field="delivery_note_line",
            link_column="sales_order_line",
            link_cast="::text",
            order_line_join="ol.id = l.sales_order_line",
        ),
    ),
    "purchase-order": SourceSpec(
        name="purchase-order",
        invoice_kind=_PURCHASE_KIND,
        feature="purchasing.orders",
        module_label="Purchasing",
        source_key=PURCHASE_ORDER,
        party_entity=SUPPLIER,
        party_field="supplier",
        party_id_field="supplier_id",
        date_field="order_date",
        level="order",
        order_label="purchase order",
        order_table="purchasing.purchase_order",
        order_line_table="purchasing.purchase_order_line",
        order_header_field="purchase_order",
        order_line_field="purchase_order_line",
    ),
    "purchase-receipt": SourceSpec(
        name="purchase-receipt",
        invoice_kind=_PURCHASE_KIND,
        feature="purchasing.orders",
        module_label="Purchasing",
        source_key=PURCHASE_RECEIPT,
        party_entity=SUPPLIER,
        party_field="supplier",
        party_id_field="supplier_id",
        date_field="posting_date",
        level="document",
        order_label="purchase order",
        order_table="purchasing.purchase_order",
        order_line_table="purchasing.purchase_order_line",
        order_header_field="purchase_order",
        order_line_field="purchase_order_line",
        document=DocumentLevel(
            label="purchase receipt",
            table="purchasing.purchase_receipt",
            line_table="purchasing.purchase_receipt_line",
            order_column="purchase_order",
            header_field="purchase_receipt",
            line_field="purchase_receipt_line",
            link_column="purchase_order_line",
            link_cast="",
            order_line_join="ol.id::text = l.purchase_order_line",
        ),
    ),
}


def source_for(name: str) -> SourceSpec:
    """The conversion spec for ``name`` (``KeyError`` is a wiring bug)."""
    return SOURCES[name]


def parse_id(value: object, *, field: str) -> UUID | None:
    """Parse an optional UUID text column (400 when malformed)."""
    if value is None:
        return None
    try:
        return UUID(str(value))
    except (ValueError, TypeError, AttributeError) as exc:
        raise errors.ValidationError(
            f"Invalid source reference {value!r}",
            field_errors=[{"field": field, "message": "is not a valid id"}],
        ) from exc


def select_open_lines(
    remaining: Sequence[Mapping[str, object]],
    requested: Sequence[Mapping[str, object]] | None,
) -> list[dict[str, object]]:
    """Pick the lines to invoice: every open line, or an explicit selection.

    ``requested`` entries name a source line in ``line`` and a quantity;
    an unknown or fully billed line and a quantity above the open
    remainder are refused with a 400. Without a selection every open line
    is billed at exactly its open remainder, never the source line's
    original quantity (a partial invoice may already have consumed part
    of it).
    """
    if requested is None:
        return [{**row, "qty": to_decimal(row["remaining"])} for row in remaining]
    wanted: dict[UUID, Decimal] = {}
    for index, item in enumerate(requested):
        try:
            line_id = UUID(str(item.get("line")))
        except (ValueError, TypeError, AttributeError) as exc:
            raise errors.ValidationError(
                f"Invalid lines[{index}]: line is not a valid id",
                field_errors=[{"field": f"lines[{index}].line", "message": "not a valid id"}],
            ) from exc
        if line_id in wanted:
            raise errors.ValidationError(
                f"Invalid lines[{index}]: the source line is repeated",
                field_errors=[{"field": f"lines[{index}].line", "message": "line appears twice"}],
            )
        qty = to_decimal(item.get("qty"))
        if qty <= 0:
            raise errors.ValidationError(
                f"Invalid lines[{index}]: quantity must be greater than zero",
                field_errors=[
                    {"field": f"lines[{index}].qty", "message": "must be greater than zero"}
                ],
            )
        wanted[line_id] = qty
    by_id = {UUID(str(row["id"])): row for row in remaining}
    picked: list[dict[str, object]] = []
    for line_id, qty in wanted.items():
        row = by_id.get(line_id)
        if row is None:
            raise errors.ValidationError(
                f"Source line {line_id} has nothing left to invoice",
                field_errors=[{"field": "lines", "message": "source line is closed or unknown"}],
            )
        if qty > to_decimal(row["remaining"]):
            raise errors.ValidationError(
                f"Source line {line_id} bills {qty} but only {row['remaining']} is open",
                field_errors=[{"field": "lines", "message": "quantity exceeds the open remainder"}],
            )
        picked.append({**row, "qty": qty})
    return picked


async def party_name(
    connection: asyncpg.Connection, *, tenant_id: UUID, entity: str, party_id: object
) -> str | None:
    """Display name of a customer or supplier (``None`` when unavailable).

    Only called from a conversion whose source feature is available, so
    the party module's table exists (Sales hard-depends CRM, Purchasing
    owns Supplier); an unknown or deleted party reads as no name.
    """
    parsed = parse_id(party_id, field="customer")
    if parsed is None:
        return None
    if entity == CUSTOMER:
        table, column = "crm.customer", "customer_name"
    elif entity == SUPPLIER:
        table, column = "purchasing.supplier", "supplier_name"
    else:  # pragma: no cover - wiring guard
        raise ValueError(f"unknown party entity {entity!r}")
    name = await connection.fetchval(
        f"SELECT {column} FROM {table} WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
        parsed,
        tenant_id,
    )
    return str(name) if name is not None else None


async def item_names(
    connection: asyncpg.Connection, *, tenant_id: UUID, item_ids: Sequence[object]
) -> dict[str, str]:
    """Display names for inventory items by id, keyed by id text.

    Only called from a Sales/Purchasing conversion, both of which
    hard-depend Inventory, so the table exists; unknown items fall back
    to their id in the conversion payload.
    """
    wanted = [UUID(str(item)) for item in item_ids if item is not None]
    if not wanted:
        return {}
    rows = await connection.fetch(
        "SELECT id, item_name FROM inventory.item"
        " WHERE tenant_id = $1 AND id = ANY($2::uuid[]) AND deleted_at IS NULL",
        tenant_id,
        wanted,
    )
    return {str(row["id"]): str(row["item_name"]) for row in rows}


async def _order_lines(
    connection: asyncpg.Connection, *, tenant_id: UUID, spec: SourceSpec, order_id: UUID
) -> list[dict[str, object]]:
    """Order lines with the quantity still open for invoicing (derived links counted)."""
    billed = spec.billing_spec.billed_order_sql(correlation="l.id::text")
    rows = await connection.fetch(
        "SELECT l.id, l.item, l.qty, l.rate, l.tax_rate," + billed + " AS billed"
        f" FROM {spec.order_line_table} l"
        " WHERE l.tenant_id = $1 AND l.parent_id = $2 AND l.parent_field = 'lines'"
        " AND l.deleted_at IS NULL ORDER BY l.idx ASC, l.id ASC",
        tenant_id,
        order_id,
    )
    open_lines: list[dict[str, object]] = []
    for row in rows:
        remaining = to_decimal(row["qty"]) - to_decimal(row["billed"])
        if remaining > 0:
            open_lines.append(
                {
                    "id": UUID(str(row["id"])),
                    "item": UUID(str(row["item"])),
                    "qty": to_decimal(row["qty"]),
                    "rate": to_decimal(row["rate"]),
                    "tax_rate": to_decimal(row["tax_rate"]),
                    "remaining": remaining,
                    "linked_order": UUID(str(row["id"])),
                }
            )
    return open_lines


async def _document_lines(
    connection: asyncpg.Connection, *, tenant_id: UUID, spec: SourceSpec, document_id: UUID
) -> list[dict[str, object]]:
    """Delivery/receipt lines with the quantity open on both levels.

    A line's open quantity is the smaller of what is unbilled on the
    delivery/receipt line itself and what is unbilled on the order line
    it fulfils, so invoicing the order first also closes the matching
    delivery/receipt quantity (and vice versa).
    """
    document = spec.document
    if document is None:
        return []
    document_billed = spec.billed_document_sql(correlation="l.id::text")
    order_billed = spec.billed_order_sql(correlation=document.link("l"))
    rows = await connection.fetch(
        "SELECT l.id, l.item, l.qty, COALESCE(l.rate, ol.rate) AS rate,"
        f" ol.tax_rate AS tax_rate, {document.link('l')} AS linked_order,"
        f"{document_billed} AS billed, ol.qty AS order_qty,{order_billed} AS order_billed"
        f" FROM {document.line_table} l"
        f" LEFT JOIN {spec.order_line_table} ol"
        f"   ON {document.order_line_join} AND ol.tenant_id = l.tenant_id"
        " WHERE l.tenant_id = $1 AND l.parent_id = $2 AND l.parent_field = 'lines'"
        " AND l.deleted_at IS NULL ORDER BY l.idx ASC, l.id ASC",
        tenant_id,
        document_id,
    )
    open_lines: list[dict[str, object]] = []
    for row in rows:
        remaining = to_decimal(row["qty"]) - to_decimal(row["billed"])
        linked_order = parse_id(row["linked_order"], field=spec.order_line_field)
        if linked_order is not None and row["order_qty"] is not None:
            order_remaining = to_decimal(row["order_qty"]) - to_decimal(row["order_billed"])
            remaining = min(remaining, order_remaining)
        if remaining <= 0:
            continue
        open_lines.append(
            {
                "id": UUID(str(row["id"])),
                "item": UUID(str(row["item"])),
                "qty": to_decimal(row["qty"]),
                "rate": to_decimal(row["rate"]),
                "tax_rate": to_decimal(row["tax_rate"]),
                "remaining": remaining,
                "linked_order": linked_order,
            }
        )
    return open_lines


async def open_lines(
    connection: asyncpg.Connection, *, tenant_id: UUID, spec: SourceSpec, source_id: UUID
) -> list[dict[str, object]]:
    """Open lines of one source document (order, delivery note or receipt)."""
    if spec.document_level:
        return await _document_lines(
            connection, tenant_id=tenant_id, spec=spec, document_id=source_id
        )
    return await _order_lines(connection, tenant_id=tenant_id, spec=spec, order_id=source_id)
