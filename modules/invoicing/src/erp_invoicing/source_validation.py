"""Invoice source validation: over-billing caps and row locks (issue #60).

One implementation driven by :class:`~erp_invoicing.sources.SourceSpec`
covers all four sources and both levels. Every invoice line's effective
order line is derived server-side (its own link, else the link of the
delivery/receipt line it names), so a hand-built delivery-only or
receipt-only line cannot escape the order quantity. The referenced
source rows are locked before the quantities are compared, and every
non-cancelled invoice (drafts allocate, cancelled frees) is counted.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from uuid import UUID

import asyncpg
from erp_core import errors

from erp_invoicing.documents import InvoiceKind
from erp_invoicing.money import to_decimal
from erp_invoicing.sources import SOURCES, SourceSpec, parse_id

__all__ = ["validate_sources", "validation_source"]


def validation_source(kind: InvoiceKind) -> SourceSpec:
    """The two-level spec used at submit for a sales or purchase invoice.

    It covers both an order-only invoice and a delivery/receipt-linked
    one, so one validation path handles every stored shape — including a
    hand-built line that names only the delivery/receipt link.
    """
    return SOURCES["delivery-note" if kind.receivable else "purchase-receipt"]


@dataclass(frozen=True, slots=True)
class _SourceState:
    """Loaded source rows, derived quantities and other-invoice totals."""

    spec: SourceSpec
    order_id: UUID | None
    document_id: UUID | None
    order_quantities: dict[UUID, Decimal]
    document_quantities: dict[UUID, Decimal]
    order_lines: dict[UUID, dict[str, Any]]
    document_lines: dict[UUID, dict[str, Any]]
    billed_order: dict[UUID, Decimal]
    billed_document: dict[UUID, Decimal]


def _where(index: int, field: str) -> str:
    return f"lines[{index}].{field}"


def _refuse(message: str, *, index: int, field: str, reason: str) -> errors.ValidationError:
    return errors.ValidationError(
        message,
        field_errors=[{"field": _where(index, field), "message": reason}],
    )


async def _source_header(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    table: str,
    source_id: UUID,
    label: str,
) -> dict[str, Any]:
    """Load one submitted source document (400 when missing or not submitted)."""
    row = await connection.fetchrow(
        f"SELECT * FROM {table} WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
        source_id,
        tenant_id,
    )
    if row is None:
        raise errors.ValidationError(
            f"Invalid invoice: the source {label} is unknown in this tenant",
            field_errors=[{"field": label, "message": "source document is unknown"}],
        )
    if int(row["docstatus"]) != 1:
        raise errors.ValidationError(
            f"Invalid invoice: the source {label} is not submitted",
            field_errors=[{"field": label, "message": "submit the source document first"}],
        )
    return dict(row)


async def _source_rows(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    table: str,
    ids: Sequence[UUID],
    extra_columns: str = "",
) -> dict[UUID, dict[str, Any]]:
    """Load source lines by id (tenant-scoped)."""
    if not ids:
        return {}
    rows = await connection.fetch(
        f"SELECT id, parent_id, item, qty{extra_columns} FROM {table}"
        " WHERE tenant_id = $1 AND id = ANY($2::uuid[]) AND deleted_at IS NULL",
        tenant_id,
        list(ids),
    )
    return {UUID(str(row["id"])): dict(row) for row in rows}


async def _lock_rows(
    connection: asyncpg.Connection, *, tenant_id: UUID, table: str, ids: Sequence[UUID]
) -> None:
    """Lock source lines in id order (serializes concurrent invoice submits)."""
    if not ids:
        return
    await connection.fetch(
        f"SELECT id FROM {table}"
        " WHERE tenant_id = $1 AND id = ANY($2::uuid[]) ORDER BY id FOR UPDATE",
        tenant_id,
        sorted(set(ids)),
    )


def _sum_by(lines: Sequence[Mapping[str, Any]], field: str) -> dict[UUID, Decimal]:
    """Sum each invoice line's quantity by source line id."""
    totals: dict[UUID, Decimal] = {}
    for line in lines:
        raw = line.get(field)
        if raw is None:
            continue
        key = parse_id(raw, field=field)
        if key is None:
            continue
        totals[key] = totals.get(key, Decimal(0)) + to_decimal(line.get("qty"))
    return totals


async def _billed_order_rows(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    spec: SourceSpec,
    invoice_id: UUID,
    ids: Sequence[UUID],
) -> dict[UUID, Decimal]:
    """Quantities billed by other invoices on these order lines."""
    if not ids:
        return {}
    order_expr = spec.effective_order_expr()
    line_table = spec.invoice_kind.line_table
    parent_table = spec.invoice_kind.parent_table
    document = spec.document
    # Two spelled-out statements (with and without the delivery/receipt
    # line join, see ``SourceSpec.document_join``) keep every join and its
    # tenant predicate in literal text the CI tenant-SQL guard can prove.
    if document is None:
        sql = (
            f"SELECT {order_expr} AS source, SUM(il.qty) AS qty"
            f" FROM {line_table} il"
            f" JOIN {parent_table} i ON i.id = il.parent_id AND i.tenant_id = il.tenant_id"
            " WHERE il.tenant_id = $1 AND i.docstatus <> 2 AND i.id <> $3"
            " AND il.deleted_at IS NULL AND i.deleted_at IS NULL"
            f" AND {order_expr} = ANY($2::text[])"
            f" GROUP BY {order_expr}"
        )
    else:
        sql = (
            f"SELECT {order_expr} AS source, SUM(il.qty) AS qty"
            f" FROM {line_table} il"
            f" JOIN {parent_table} i ON i.id = il.parent_id AND i.tenant_id = il.tenant_id"
            f" LEFT JOIN {document.line_table} dl"
            f" ON dl.id::text = il.{document.line_field}"
            " AND dl.tenant_id = il.tenant_id AND dl.deleted_at IS NULL"
            " WHERE il.tenant_id = $1 AND i.docstatus <> 2 AND i.id <> $3"
            " AND il.deleted_at IS NULL AND i.deleted_at IS NULL"
            f" AND {order_expr} = ANY($2::text[])"
            f" GROUP BY {order_expr}"
        )
    rows = await connection.fetch(sql, tenant_id, [str(value) for value in ids], invoice_id)
    return {UUID(str(row["source"])): to_decimal(row["qty"]) for row in rows}


async def _billed_document_rows(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    spec: SourceSpec,
    invoice_id: UUID,
    ids: Sequence[UUID],
) -> dict[UUID, Decimal]:
    """Quantities billed by other invoices on these delivery/receipt lines."""
    document = spec.document
    if document is None or not ids:
        return {}
    rows = await connection.fetch(
        f"SELECT il.{document.line_field} AS source, SUM(il.qty) AS qty"
        f" FROM {spec.invoice_kind.line_table} il"
        f" JOIN {spec.invoice_kind.parent_table} i"
        "   ON i.id = il.parent_id AND i.tenant_id = il.tenant_id"
        " WHERE il.tenant_id = $1 AND i.docstatus <> 2 AND i.id <> $3"
        " AND il.deleted_at IS NULL AND i.deleted_at IS NULL"
        f" AND il.{document.line_field} = ANY($2::text[])"
        f" GROUP BY il.{document.line_field}",
        tenant_id,
        [str(value) for value in ids],
        invoice_id,
    )
    return {UUID(str(row["source"])): to_decimal(row["qty"]) for row in rows}


async def _validate_headers(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    spec: SourceSpec,
    header: Mapping[str, Any],
) -> tuple[UUID | None, UUID | None]:
    """Validate the header's source documents and return their ids.

    The header's order (when named) is submitted; a delivery/receipt
    header, when named, is submitted and belongs to that order. The
    order id is derived from the document when the header names none.
    """
    order_id = parse_id(header.get(spec.order_header_field), field=spec.order_header_field)
    if order_id is not None:
        await _source_header(
            connection,
            tenant_id=tenant_id,
            table=spec.order_table,
            source_id=order_id,
            label=spec.order_label,
        )
    document = spec.document
    if document is None:
        return order_id, None
    document_id = parse_id(header.get(document.header_field), field=document.header_field)
    if document_id is None:
        return order_id, None
    document_header = await _source_header(
        connection,
        tenant_id=tenant_id,
        table=document.table,
        source_id=document_id,
        label=document.label,
    )
    linked_order = UUID(str(document_header[document.order_column]))
    if order_id is not None and linked_order != order_id:
        raise errors.ValidationError(
            f"Invalid invoice: the source {document.label} belongs to another {spec.order_label}",
            field_errors=[
                {
                    "field": document.header_field,
                    "message": f"does not belong to the invoice's {spec.order_label}",
                }
            ],
        )
    await _source_header(
        connection,
        tenant_id=tenant_id,
        table=spec.order_table,
        source_id=linked_order,
        label=spec.order_label,
    )
    return linked_order, document_id


def _derive_order_quantities(
    spec: SourceSpec,
    *,
    lines: Sequence[Mapping[str, Any]],
    document_lines: Mapping[UUID, Mapping[str, Any]],
) -> dict[UUID, Decimal]:
    """Invoice quantities per effective order line (derived links included).

    A line that names only a delivery/receipt line contributes to the
    order line that document line fulfils; a line with its own order link
    already counted through :func:`_sum_by`. The same quantity is never
    counted twice.
    """
    totals = _sum_by(lines, spec.order_line_field)
    document = spec.document
    if document is None:
        return totals
    for line in lines:
        if line.get(spec.order_line_field) is not None:
            continue
        document_ref = parse_id(line.get(document.line_field), field=document.line_field)
        if document_ref is None:
            continue
        source = document_lines.get(document_ref)
        if source is None:
            continue
        linked = parse_id(source.get("linked_order"), field=spec.order_line_field)
        if linked is None:
            continue
        totals[linked] = totals.get(linked, Decimal(0)) + to_decimal(line.get("qty"))
    return totals


async def _load_source_state(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    spec: SourceSpec,
    invoice_id: UUID,
    header: Mapping[str, Any],
    lines: Sequence[Mapping[str, Any]],
) -> _SourceState:
    """Load and lock every referenced source row before checking quantities."""
    order_id, document_id = await _validate_headers(
        connection, tenant_id=tenant_id, spec=spec, header=header
    )
    document = spec.document
    document_quantities = _sum_by(lines, document.line_field) if document is not None else {}
    document_lines = (
        await _source_rows(
            connection,
            tenant_id=tenant_id,
            table=document.line_table,
            ids=list(document_quantities),
            extra_columns=(f", {document.link_column}{document.link_cast} AS linked_order"),
        )
        if document is not None
        else {}
    )
    order_quantities = _derive_order_quantities(spec, lines=lines, document_lines=document_lines)
    await _lock_rows(
        connection, tenant_id=tenant_id, table=spec.order_line_table, ids=list(order_quantities)
    )
    if document is not None:
        await _lock_rows(
            connection,
            tenant_id=tenant_id,
            table=document.line_table,
            ids=list(document_quantities),
        )
    order_lines = await _source_rows(
        connection,
        tenant_id=tenant_id,
        table=spec.order_line_table,
        ids=list(order_quantities),
    )
    billed_order = await _billed_order_rows(
        connection,
        tenant_id=tenant_id,
        spec=spec,
        invoice_id=invoice_id,
        ids=list(order_quantities),
    )
    billed_document = await _billed_document_rows(
        connection,
        tenant_id=tenant_id,
        spec=spec,
        invoice_id=invoice_id,
        ids=list(document_quantities),
    )
    return _SourceState(
        spec=spec,
        order_id=order_id,
        document_id=document_id,
        order_quantities=order_quantities,
        document_quantities=document_quantities,
        order_lines=order_lines,
        document_lines=document_lines,
        billed_order=billed_order,
        billed_document=billed_document,
    )


def _check_document_line(
    state: _SourceState, *, index: int, line: Mapping[str, Any]
) -> UUID | None:
    """Check one delivery/receipt-linked line; return its derived order line."""
    document = state.spec.document
    if document is None:
        return None
    document_ref = parse_id(line.get(document.line_field), field=document.line_field)
    if document_ref is None:
        return None
    source = state.document_lines.get(document_ref)
    if source is None:
        raise _refuse(
            f"Invalid invoice: a source {document.label} line is unknown",
            index=index,
            field=document.line_field,
            reason="source line is unknown in this tenant",
        )
    if state.document_id is None or UUID(str(source["parent_id"])) != state.document_id:
        raise _refuse(
            f"Invalid invoice: a source {document.label} line belongs to another {document.label}",
            index=index,
            field=document.line_field,
            reason=f"source line belongs to another {document.label}",
        )
    item_id = parse_id(line.get("item_id"), field="item_id")
    if item_id is not None and item_id != UUID(str(source["item"])):
        raise _refuse(
            f"Invalid invoice: the item differs from the source {document.label} line",
            index=index,
            field="item_id",
            reason="must match the source line item",
        )
    others = state.billed_document.get(document_ref, Decimal(0))
    if state.document_quantities.get(document_ref, Decimal(0)) + others > to_decimal(source["qty"]):
        raise _refuse(
            f"Invalid invoice: the quantity over-bills the {document.label} line",
            index=index,
            field="qty",
            reason=f"only {to_decimal(source['qty']) - others} left to invoice",
        )
    return parse_id(source.get("linked_order"), field=state.spec.order_line_field)


def _check_order_line(
    state: _SourceState, *, index: int, line: Mapping[str, Any], derived: UUID | None
) -> None:
    """Check one line against its effective order line (when it has one)."""
    spec = state.spec
    order_ref = parse_id(line.get(spec.order_line_field), field=spec.order_line_field)
    if order_ref is not None and derived is not None and order_ref != derived:
        document = spec.document
        label = document.label if document is not None else "source document"
        raise _refuse(
            f"Invalid invoice: the {spec.order_label} line and the {label} line do not match",
            index=index,
            field=spec.order_line_field,
            reason=f"must be the {label} line's {spec.order_label} line",
        )
    target = order_ref or derived
    if target is None:
        return
    source = state.order_lines.get(target)
    if source is None:
        raise _refuse(
            f"Invalid invoice: a source {spec.order_label} line is unknown",
            index=index,
            field=spec.order_line_field,
            reason="source line is unknown in this tenant",
        )
    if state.order_id is None or UUID(str(source["parent_id"])) != state.order_id:
        raise _refuse(
            f"Invalid invoice: a source {spec.order_label} line"
            f" belongs to another {spec.order_label}",
            index=index,
            field=spec.order_line_field,
            reason=f"source line belongs to another {spec.order_label}",
        )
    item_id = parse_id(line.get("item_id"), field="item_id")
    if item_id is not None and item_id != UUID(str(source["item"])):
        raise _refuse(
            f"Invalid invoice: the item differs from the source {spec.order_label} line",
            index=index,
            field="item_id",
            reason="must match the source line item",
        )
    others = state.billed_order.get(target, Decimal(0))
    if state.order_quantities.get(target, Decimal(0)) + others > to_decimal(source["qty"]):
        raise _refuse(
            f"Invalid invoice: the quantity over-bills the {spec.order_label} line",
            index=index,
            field="qty",
            reason=f"only {to_decimal(source['qty']) - others} left to invoice",
        )


async def validate_sources(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    spec: SourceSpec,
    invoice_id: UUID,
    header: Mapping[str, Any],
    lines: Sequence[Mapping[str, Any]],
) -> None:
    """Validate source links and over-billing on one invoice (submit path).

    Derives every line's effective order line (its own link, else the
    delivery/receipt line's link), locks all referenced source rows, and
    refuses a quantity that would bill more than either source line
    allows across every non-cancelled invoice. A delivery-only or
    receipt-only line is therefore capped by its order line too. Manual
    lines (no source ids) pass untouched.
    """
    state = await _load_source_state(
        connection,
        tenant_id=tenant_id,
        spec=spec,
        invoice_id=invoice_id,
        header=header,
        lines=lines,
    )
    for index, line in enumerate(lines):
        derived = _check_document_line(state, index=index, line=line)
        _check_order_line(state, index=index, line=line, derived=derived)
