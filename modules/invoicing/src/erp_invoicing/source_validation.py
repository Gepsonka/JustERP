"""Invoice source validation: over-billing caps and row locks (issue #60).

One implementation driven by :class:`~erp_invoicing.sources.SourceSpec`
covers all four sources and both levels. Every invoice line's effective
order line is derived server-side (its own link, else the link of the
delivery/receipt line it names), so a hand-built delivery-only or
receipt-only line cannot escape the order quantity. The referenced
source rows are locked before the quantities are compared, and every
non-cancelled invoice (drafts allocate, cancelled frees) is counted.
Source headers and lines are read and locked through the owner's
``invoice_sources`` service (batched per level); billed quantities come
from this module's own invoice lines.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from uuid import UUID

import asyncpg
from erp_core import errors

from erp_invoicing.kinds import InvoiceKind
from erp_invoicing.money import to_decimal
from erp_invoicing.sources import (
    SOURCES,
    Billed,
    OverBilledError,
    SourceLevel,
    SourceSpec,
    billed_quantities,
    lock_source_lines,
    parse_id,
    source_service,
)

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
    order_lines: Mapping[UUID, Any]
    document_lines: Mapping[UUID, Any]
    billed: Billed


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
    spec: SourceSpec,
    level: SourceLevel,
    source_id: UUID,
    label: str,
    services: Any = None,
) -> Any:
    """Load one submitted source document's header (400 when missing or not submitted)."""
    headers = await source_service(spec, services).headers(
        connection, tenant_id=tenant_id, level=level, ids=[source_id]
    )
    header = headers.get(source_id)
    if header is None:
        raise errors.ValidationError(
            f"Invalid invoice: the source {label} is unknown in this tenant",
            field_errors=[{"field": label, "message": "source document is unknown"}],
        )
    if int(header.docstatus) != 1:
        raise errors.ValidationError(
            f"Invalid invoice: the source {label} is not submitted",
            field_errors=[{"field": label, "message": "submit the source document first"}],
        )
    return header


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


async def _validate_headers(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    spec: SourceSpec,
    header: Mapping[str, Any],
    services: Any = None,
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
            spec=spec,
            level="order",
            source_id=order_id,
            label=spec.order_label,
            services=services,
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
        spec=spec,
        level="document",
        source_id=document_id,
        label=document.label,
        services=services,
    )
    linked_order = UUID(str(document_header.order))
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
        spec=spec,
        level="order",
        source_id=linked_order,
        label=spec.order_label,
        services=services,
    )
    return linked_order, document_id


def _derive_order_quantities(
    spec: SourceSpec,
    *,
    lines: Sequence[Mapping[str, Any]],
    document_lines: Mapping[UUID, Any],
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
        linked = source.order_line
        if linked is None:
            continue
        totals[linked] = totals.get(linked, Decimal(0)) + to_decimal(line.get("qty"))
    return totals


def _references_sources(
    spec: SourceSpec, *, header: Mapping[str, Any], lines: Sequence[Mapping[str, Any]]
) -> bool:
    """Whether the header or any line names a source order or delivery/receipt."""
    header_fields = [spec.order_header_field]
    line_fields = [spec.order_line_field]
    if spec.document is not None:
        header_fields.append(spec.document.header_field)
        line_fields.append(spec.document.line_field)
    if any(header.get(field) not in (None, "") for field in header_fields):
        return True
    return any(line.get(field) not in (None, "") for line in lines for field in line_fields)


async def _load_source_state(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    spec: SourceSpec,
    invoice_id: UUID,
    header: Mapping[str, Any],
    lines: Sequence[Mapping[str, Any]],
    services: Any = None,
) -> _SourceState:
    """Load and lock every referenced source row before checking quantities."""
    order_id, document_id = await _validate_headers(
        connection, tenant_id=tenant_id, spec=spec, header=header, services=services
    )
    service = source_service(spec, services)
    document = spec.document
    document_quantities = _sum_by(lines, document.line_field) if document is not None else {}
    document_lines = (
        await service.lines(
            connection, tenant_id=tenant_id, level="document", ids=list(document_quantities)
        )
        if document is not None
        else {}
    )
    order_quantities = _derive_order_quantities(spec, lines=lines, document_lines=document_lines)
    await lock_source_lines(
        connection,
        tenant_id=tenant_id,
        spec=spec,
        order_ids=list(order_quantities),
        document_ids=list(document_quantities),
        services=services,
    )
    order_lines = await service.lines(
        connection, tenant_id=tenant_id, level="order", ids=list(order_quantities)
    )
    billed = await billed_quantities(
        connection,
        tenant_id=tenant_id,
        spec=spec,
        order_ids=list(order_quantities),
        document_ids=list(document_quantities),
        exclude_invoice=invoice_id,
        services=services,
    )
    return _SourceState(
        spec=spec,
        order_id=order_id,
        document_id=document_id,
        order_quantities=order_quantities,
        document_quantities=document_quantities,
        order_lines=order_lines,
        document_lines=document_lines,
        billed=billed,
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
    if state.document_id is None or source.parent_id != state.document_id:
        raise _refuse(
            f"Invalid invoice: a source {document.label} line belongs to another {document.label}",
            index=index,
            field=document.line_field,
            reason=f"source line belongs to another {document.label}",
        )
    item_id = parse_id(line.get("item_id"), field="item_id")
    if item_id is not None and item_id != source.item:
        raise _refuse(
            f"Invalid invoice: the item differs from the source {document.label} line",
            index=index,
            field="item_id",
            reason="must match the source line item",
        )
    others = state.billed.document.get(document_ref, Decimal(0))
    if state.document_quantities.get(document_ref, Decimal(0)) + others > to_decimal(source.qty):
        raise OverBilledError(
            document.label,
            field=_where(index, "qty"),
            left=to_decimal(source.qty) - others,
            drafts=state.billed.drafts.get(document_ref, ()),
        )
    linked: UUID | None = source.order_line
    return linked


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
    if state.order_id is None or source.parent_id != state.order_id:
        raise _refuse(
            f"Invalid invoice: a source {spec.order_label} line"
            f" belongs to another {spec.order_label}",
            index=index,
            field=spec.order_line_field,
            reason=f"source line belongs to another {spec.order_label}",
        )
    item_id = parse_id(line.get("item_id"), field="item_id")
    if item_id is not None and item_id != source.item:
        raise _refuse(
            f"Invalid invoice: the item differs from the source {spec.order_label} line",
            index=index,
            field="item_id",
            reason="must match the source line item",
        )
    others = state.billed.order.get(target, Decimal(0))
    if state.order_quantities.get(target, Decimal(0)) + others > to_decimal(source.qty):
        raise OverBilledError(
            spec.order_label,
            field=_where(index, "qty"),
            left=to_decimal(source.qty) - others,
            drafts=state.billed.drafts.get(target, ()),
        )


def _at_source_price(state: _SourceState, *, line: Mapping[str, Any], derived: UUID | None) -> bool:
    """Whether ``line`` has the rate and discount of a source line it bills."""
    document = state.spec.document
    order_ref = parse_id(line.get(state.spec.order_line_field), field=state.spec.order_line_field)
    document_ref = (
        parse_id(line.get(document.line_field), field=document.line_field) if document else None
    )
    order_line = order_ref or derived
    price = (to_decimal(line.get("rate")), to_decimal(line.get("discount_percent")))
    sources = (
        state.document_lines.get(document_ref) if document_ref is not None else None,
        state.order_lines.get(order_line) if order_line is not None else None,
    )
    return any(
        price == (to_decimal(source.rate), to_decimal(source.discount_percent))
        for source in sources
        if source is not None and source.rate is not None
    )


async def validate_sources(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    spec: SourceSpec,
    invoice_id: UUID,
    header: Mapping[str, Any],
    lines: Sequence[Mapping[str, Any]],
    services: Any = None,
) -> bool:
    """Validate source links and over-billing on one invoice (submit path).

    Derives every line's effective order line (its own link, else the
    delivery/receipt line's link), locks all referenced source rows, and
    refuses a quantity that would bill more than either source line
    allows across every non-cancelled invoice. A delivery-only or
    receipt-only line is therefore capped by its order line too. Manual
    lines (no source ids) pass untouched.

    Returns whether every line bills a source line at that line's price: only
    then may the invoice be worth zero.
    """
    if not _references_sources(spec, header=header, lines=lines):
        # A manual invoice touches no source module: no service lookup, so
        # it posts in a build without Sales/Purchasing (§9.12).
        return False
    state = await _load_source_state(
        connection,
        tenant_id=tenant_id,
        spec=spec,
        invoice_id=invoice_id,
        header=header,
        lines=lines,
        services=services,
    )
    at_source_price = True
    for index, line in enumerate(lines):
        derived = _check_document_line(state, index=index, line=line)
        _check_order_line(state, index=index, line=line, derived=derived)
        at_source_price = at_source_price and _at_source_price(state, line=line, derived=derived)
    return at_source_price
