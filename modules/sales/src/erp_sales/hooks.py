"""Sales lifecycle hooks: totals, order status and stock posting (issue #48).

All hooks run inside the document's transaction
(``ARCHITECTURE.md`` §10.3): raising rolls the write back, so a
refused total, an over-delivery or a stock shortage leaves no trace.

Totals run in ``after_insert`` / ``after_update`` rather than in the
owner controllers' ``validate``: the engine hands ``validate`` only the
parent columns (the child rows land in the child table after
``before_insert``), so the math needs the stored lines. The hooks call
the owner controller's :meth:`compute_totals` — the single
implementation of the money rules — and persist line amounts plus
header totals with the same connection.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from erp_core import errors

from erp_sales import documents
from erp_sales.documents import (
    DELIVERY_NOTE,
    DOCUMENT_KINDS,
    QUOTATION,
    SALES_ORDER,
    DocumentKind,
    delivered_per_order_line,
    undelivered_lines,
)

__all__ = [
    "coerce_dates",
    "guard_delivery_link_on_insert",
    "guard_delivery_link_on_update",
    "guard_order_status_on_insert",
    "guard_order_status_on_update",
    "mark_order_cancelled_on_cancel",
    "mark_order_to_deliver_on_submit",
    "post_delivery_on_submit",
    "recalculate",
    "refuse_empty_delivery_before_submit",
    "reverse_delivery_before_cancel",
]

STOCK_ENTRY: str = "inventory.StockEntry"

#: Date fields per priced document, for the PATCH coercion below.
_DATE_FIELDS: Final = {
    QUOTATION: ("valid_until",),
    SALES_ORDER: ("order_date", "delivery_date"),
    DELIVERY_NOTE: ("posting_date",),
}


def coerce_dates(entity: str) -> Any:
    """Build the ``before_update`` date-coercion hook for ``entity``.

    The generic PATCH merges the stored document (dates serialized as
    ISO strings by the read path) with the body and binds the merged
    values raw, so updating any dated document fails in asyncpg's date
    codec. Coercing the entity's date fields back to :class:`date`
    before the engine UPDATE keeps sales PATCHes working without
    touching the shared write path.
    """
    fields = _DATE_FIELDS[entity]

    async def _coerce(doc: Any, ctx: Any) -> None:
        del ctx
        if not isinstance(doc, dict):
            return
        for field in fields:
            value = doc.get(field)
            if isinstance(value, str) and value:
                try:
                    doc[field] = date.fromisoformat(value)
                except ValueError:
                    continue

    _coerce.__name__ = f"coerce_{entity.split('.')[1].lower()}_dates_on_update"
    return _coerce


async def guard_order_status_on_insert(doc: Any, ctx: Any) -> None:
    """New sales orders always start as Draft (server-managed status).

    The status only moves through the lifecycle and delivery hooks;
    resetting on insert also keeps amendments (which copy the cancelled
    original's columns) starting clean instead of inheriting Cancelled.
    """
    del ctx
    if isinstance(doc, dict):
        doc["status"] = "Draft"


async def guard_order_status_on_update(doc: Any, ctx: Any) -> None:
    """Refuse client-driven sales order status changes (400).

    Compares the merged document against the stored row: the two agree
    unless the PATCH body touched the status, which only the
    submit/cancel/delivery hooks may move (via SQL, bypassing hooks).
    """
    if not isinstance(doc, dict):
        return
    engine, tenant_id = _engine_state(ctx, SALES_ORDER)
    raw = getattr(ctx, "document_id", None)
    if raw is None:
        raise errors.IntegrationError(f"{SALES_ORDER} update hook has no document id")
    stored = await engine.tx.connection.fetchval(
        "SELECT status FROM sales.sales_order WHERE id = $1 AND tenant_id = $2",
        raw if isinstance(raw, UUID) else UUID(str(raw)),
        tenant_id,
    )
    if stored is not None and doc.get("status") != stored:
        raise errors.ValidationError(
            f"Invalid {SALES_ORDER} document: status is server-managed",
            field_errors=[
                {
                    "field": "status",
                    "message": "status moves only through submit, cancel and deliveries",
                }
            ],
        )


async def guard_delivery_link_on_insert(doc: Any, ctx: Any) -> None:
    """New delivery notes never carry a stock entry (stamped on submit)."""
    del ctx
    if isinstance(doc, dict):
        doc["stock_entry"] = None


async def guard_delivery_link_on_update(doc: Any, ctx: Any) -> None:
    """Refuse client-driven changes to the delivery's stock entry link."""
    if not isinstance(doc, dict):
        return
    engine, tenant_id = _engine_state(ctx, DELIVERY_NOTE)
    raw = getattr(ctx, "document_id", None)
    if raw is None:
        raise errors.IntegrationError(f"{DELIVERY_NOTE} update hook has no document id")
    stored = await engine.tx.connection.fetchval(
        "SELECT stock_entry FROM sales.delivery_note WHERE id = $1 AND tenant_id = $2",
        raw if isinstance(raw, UUID) else UUID(str(raw)),
        tenant_id,
    )
    current = str(doc.get("stock_entry")) if doc.get("stock_entry") is not None else None
    wanted = str(stored) if stored is not None else None
    if current != wanted:
        raise errors.ValidationError(
            f"Invalid {DELIVERY_NOTE} document: stock_entry is server-managed",
            field_errors=[
                {
                    "field": "stock_entry",
                    "message": "the stock entry link is stamped on submit",
                }
            ],
        )


def _engine_state(ctx: Any, entity: str) -> tuple[Any, UUID]:
    """Connection and tenant from a request hook context (§10.3 contract)."""
    engine = getattr(ctx, "engine", None)
    connection = getattr(getattr(engine, "tx", None), "connection", None)
    if connection is None:
        raise errors.IntegrationError(f"{entity} hooks need the request transaction connection")
    try:
        tenant_id = engine.tenant_id
        tenant_id = tenant_id if isinstance(tenant_id, UUID) else UUID(str(tenant_id))
    except (ValueError, TypeError, AttributeError) as exc:
        raise errors.IntegrationError(f"{entity} hooks need a tenant-scoped context") from exc
    return engine, tenant_id


async def _document_id(ctx: Any, doc: Any, kind: DocumentKind, tenant_id: UUID) -> UUID:
    """The hook's document id: the context carries it except on ``after_insert``.

    Creates dispatch ``after_insert`` before stamping ``ctx.document_id``
    (``erp_api.resource.write``), so the hook falls back to the tenant's
    unique ``name`` from the in-memory document.
    """
    raw = getattr(ctx, "document_id", None)
    if raw is not None:
        return raw if isinstance(raw, UUID) else UUID(str(raw))
    name = doc.get("name") if isinstance(doc, dict) else None
    if not name:
        raise errors.IntegrationError(f"{kind.entity} hook document has no name to resolve")
    connection = ctx.engine.tx.connection
    found = await connection.fetchval(
        f"SELECT id FROM {kind.parent_table}"
        " WHERE tenant_id = $1 AND name = $2 AND deleted_at IS NULL",
        tenant_id,
        str(name),
    )
    if found is None:
        raise errors.IntegrationError(f"{kind.entity} hook document {name!r} is not stored")
    return UUID(str(found))


def _kind_for(entity: str) -> DocumentKind:
    """The priced-document mapping for ``entity`` (KeyError is a wiring bug)."""
    return DOCUMENT_KINDS[entity]


def recalculate(entity: str) -> Any:
    """Build the ``after_insert`` / ``after_update`` totals hook for ``entity``.

    One shared implementation per priced document keeps the three
    registrations identical; the entity travels with the hook instead of
    three near-duplicate functions.
    """
    kind = _kind_for(entity)

    async def _recalculate(doc: Any, ctx: Any) -> None:
        engine, tenant_id = _engine_state(ctx, entity)
        connection = engine.tx.connection
        document_id = await _document_id(ctx, doc, kind, tenant_id)
        try:
            await documents.recalculate_totals(
                connection,
                tenant_id,
                kind,
                document_id,
                services=engine.registries.services,
                features=ctx.features,
            )
        except ValueError as exc:
            raise errors.ValidationError(
                f"Invalid {entity} document: {exc}",
                field_errors=[{"field": "lines", "message": str(exc)}],
            ) from exc

    _recalculate.__name__ = f"recalculate_{kind.parent_table}_totals"
    return _recalculate


async def mark_order_to_deliver_on_submit(doc: Any, ctx: Any) -> None:
    """Flip a submitted sales order Draft -> To Deliver (same transaction)."""
    del doc
    engine, tenant_id = _engine_state(ctx, SALES_ORDER)
    raw = getattr(ctx, "document_id", None)
    if raw is None:
        raise errors.IntegrationError(f"{SALES_ORDER} submit hook has no document id")
    document_id = raw if isinstance(raw, UUID) else UUID(str(raw))
    await engine.tx.connection.execute(
        "UPDATE sales.sales_order SET status = 'To Deliver', modified_at = now()"
        " WHERE id = $1 AND tenant_id = $2 AND status = 'Draft' AND deleted_at IS NULL",
        document_id,
        tenant_id,
    )


async def mark_order_cancelled_on_cancel(doc: Any, ctx: Any) -> None:
    """Refuse cancelling an order with live delivery notes, else mark Cancelled.

    A submitted (or draft) delivery note allocates the order's
    quantities; cancelling under it would strand the shipment. Cancel or
    delete the notes first.
    """
    del doc
    engine, tenant_id = _engine_state(ctx, SALES_ORDER)
    raw = getattr(ctx, "document_id", None)
    if raw is None:
        raise errors.IntegrationError(f"{SALES_ORDER} cancel hook has no document id")
    document_id = raw if isinstance(raw, UUID) else UUID(str(raw))
    live = await engine.tx.connection.fetchval(
        "SELECT 1 FROM sales.delivery_note"
        " WHERE tenant_id = $1 AND sales_order = $2 AND docstatus != 2 AND deleted_at IS NULL",
        tenant_id,
        document_id,
    )
    if live is not None:
        raise errors.ValidationError(
            f"Invalid {SALES_ORDER} document: delivery notes still allocate it",
            field_errors=[
                {
                    "field": "sales_order",
                    "message": "cancel or delete the delivery notes first",
                }
            ],
        )
    await engine.tx.connection.execute(
        "UPDATE sales.sales_order SET status = 'Cancelled', modified_at = now()"
        " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
        document_id,
        tenant_id,
    )


async def refuse_empty_delivery_before_submit(doc: Any, ctx: Any) -> None:
    """Guard a delivery note before it posts stock: order state and quantities.

    The order must be submitted; every linked line must name an order
    line of this note's order (with a matching item) and stay within the
    line's undelivered quantity across the other non-cancelled notes.
    """
    del doc
    engine, tenant_id = _engine_state(ctx, DELIVERY_NOTE)
    raw = getattr(ctx, "document_id", None)
    if raw is None:
        raise errors.IntegrationError(f"{DELIVERY_NOTE} submit hook has no document id")
    document_id = raw if isinstance(raw, UUID) else UUID(str(raw))
    connection = engine.tx.connection
    note = await connection.fetchrow(
        "SELECT id, sales_order, warehouse FROM sales.delivery_note"
        " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
        document_id,
        tenant_id,
    )
    if note is None:
        raise errors.NotFound(f"Unknown {DELIVERY_NOTE} document {document_id}")
    order = await connection.fetchrow(
        "SELECT id, docstatus, status FROM sales.sales_order"
        " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
        note["sales_order"],
        tenant_id,
    )
    if order is None:
        raise errors.ValidationError(
            f"Invalid {DELIVERY_NOTE} document: the sales order is unknown in this tenant",
            field_errors=[{"field": "sales_order", "message": "sales order is unknown"}],
        )
    if int(order["docstatus"]) != 1:
        raise errors.ValidationError(
            f"Invalid {DELIVERY_NOTE} document: the sales order is not submitted",
            field_errors=[
                {"field": "sales_order", "message": "submit the sales order before delivering"}
            ],
        )
    order_lines = {
        UUID(str(row["id"])): row
        for row in await connection.fetch(
            "SELECT id, item, qty FROM sales.sales_order_line"
            " WHERE tenant_id = $1 AND parent_id = $2 AND parent_field = 'lines'"
            " AND deleted_at IS NULL",
            tenant_id,
            order["id"],
        )
    }
    allocated = await delivered_per_order_line(
        connection, tenant_id, UUID(str(order["id"])), exclude_note_id=document_id
    )
    note_lines = await connection.fetch(
        "SELECT id, item, qty, sales_order_line FROM sales.delivery_note_line"
        " WHERE tenant_id = $1 AND parent_id = $2 AND parent_field = 'lines'"
        " AND deleted_at IS NULL ORDER BY idx ASC, id ASC",
        tenant_id,
        document_id,
    )
    if not note_lines:
        raise errors.ValidationError(
            f"Invalid {DELIVERY_NOTE} document: at least one line is required",
            field_errors=[{"field": "lines", "message": "at least one line is required"}],
        )
    for index, line in enumerate(note_lines):
        where = f"lines[{index}]"
        link = line["sales_order_line"]
        if link is None:
            continue
        try:
            order_line_id = UUID(str(link))
        except (ValueError, TypeError, AttributeError) as exc:
            raise errors.ValidationError(
                f"Invalid {DELIVERY_NOTE} document: {where}.sales_order_line is not a valid id",
                field_errors=[
                    {
                        "field": f"{where}.sales_order_line",
                        "message": "sales order line is not a valid id",
                    }
                ],
            ) from exc
        target = order_lines.get(order_line_id)
        if target is None:
            raise errors.ValidationError(
                f"Invalid {DELIVERY_NOTE} document:"
                f" {where}.sales_order_line is not a line of this sales order",
                field_errors=[
                    {
                        "field": f"{where}.sales_order_line",
                        "message": "sales order line belongs to another order",
                    }
                ],
            )
        if UUID(str(line["item"])) != UUID(str(target["item"])):
            raise errors.ValidationError(
                f"Invalid {DELIVERY_NOTE} document: {where}.item differs from the order line",
                field_errors=[
                    {
                        "field": f"{where}.item",
                        "message": "delivery item must match the sales order line item",
                    }
                ],
            )
        others = allocated.get(order_line_id, Decimal(0))
        if others + Decimal(str(line["qty"])) > Decimal(str(target["qty"])):
            raise errors.ValidationError(
                f"Invalid {DELIVERY_NOTE} document: {where}.qty over-delivers the order line",
                field_errors=[
                    {
                        "field": f"{where}.qty",
                        "message": f"only {Decimal(str(target['qty'])) - others} left to deliver",
                    }
                ],
            )


async def post_delivery_on_submit(doc: Any, ctx: Any) -> None:
    """Post the delivery's stock Issue and advance a fully delivered order.

    Creates and submits an ``inventory.StockEntry`` of type Issue for the
    note's lines through the engine services (same transaction: a
    shortage refuses the submit and posts nothing), stamps it back on the
    note, and flips the order to Completed when submitted deliveries
    cover every line.
    """
    del doc
    from erp_api.resource.lifecycle import submit_document

    engine, tenant_id = _engine_state(ctx, DELIVERY_NOTE)
    raw = getattr(ctx, "document_id", None)
    if raw is None:
        raise errors.IntegrationError(f"{DELIVERY_NOTE} submit hook has no document id")
    document_id = raw if isinstance(raw, UUID) else UUID(str(raw))
    connection = engine.tx.connection
    note = await connection.fetchrow(
        "SELECT id, sales_order, posting_date, warehouse, stock_entry"
        " FROM sales.delivery_note WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
        document_id,
        tenant_id,
    )
    if note is None:
        raise errors.NotFound(f"Unknown {DELIVERY_NOTE} document {document_id}")
    if note["stock_entry"] is not None:
        raise errors.ValidationError(
            f"Invalid {DELIVERY_NOTE} document: stock was already posted",
            field_errors=[{"field": "stock_entry", "message": "delivery already posted stock"}],
        )
    lines = await connection.fetch(
        "SELECT item, qty, sales_order_line FROM sales.delivery_note_line"
        " WHERE tenant_id = $1 AND parent_id = $2 AND parent_field = 'lines'"
        " AND deleted_at IS NULL ORDER BY idx ASC, id ASC",
        tenant_id,
        document_id,
    )
    entry = await ctx.insert(
        STOCK_ENTRY,
        {
            "entry_type": "Issue",
            "posting_date": note["posting_date"].isoformat()
            if isinstance(note["posting_date"], date)
            else note["posting_date"],
            "remarks": f"Delivery {note['id']}",
            "lines": [
                {
                    "item": str(line["item"]),
                    "qty": str(line["qty"]),
                    "source_warehouse": str(note["warehouse"]),
                }
                for line in lines
            ],
        },
    )
    submitted = await submit_document(engine, STOCK_ENTRY, UUID(str(entry["id"])), {"version": 1})
    await connection.execute(
        "UPDATE sales.delivery_note SET stock_entry = $1, modified_at = now()"
        " WHERE id = $2 AND tenant_id = $3",
        UUID(str(submitted["id"])),
        document_id,
        tenant_id,
    )
    # Completion counts the submitting note too: `on_submit` runs before
    # the engine flips docstatus, so the note is not submitted yet.
    order_lines = {
        UUID(str(row["id"])): Decimal(str(row["qty"]))
        for row in await connection.fetch(
            "SELECT id, qty FROM sales.sales_order_line"
            " WHERE tenant_id = $1 AND parent_id = $2 AND parent_field = 'lines'"
            " AND deleted_at IS NULL",
            tenant_id,
            note["sales_order"],
        )
    }
    others = await delivered_per_order_line(
        connection,
        tenant_id,
        UUID(str(note["sales_order"])),
        submitted_only=True,
        exclude_note_id=document_id,
    )
    covered: dict[UUID, Decimal] = dict(others)
    for line in lines:
        link = line["sales_order_line"]
        if link is None:
            continue
        line_id = UUID(str(link))
        if line_id in order_lines:
            covered[line_id] = covered.get(line_id, Decimal(0)) + Decimal(str(line["qty"]))
    if order_lines and all(
        covered.get(line_id, Decimal(0)) >= qty for line_id, qty in order_lines.items()
    ):
        await connection.execute(
            "UPDATE sales.sales_order SET status = 'Completed', modified_at = now()"
            " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
            note["sales_order"],
            tenant_id,
        )


async def reverse_delivery_before_cancel(doc: Any, ctx: Any) -> None:
    """Cancel the delivery's stock entry and reopen a completed order.

    The inventory reversal restores the bins in the same transaction;
    when the cancelled note had completed the order, the order returns
    to To Deliver. A missing entry (never submitted) cancels cleanly.
    """
    del doc
    from erp_api.resource.lifecycle import cancel_document

    engine, tenant_id = _engine_state(ctx, DELIVERY_NOTE)
    raw = getattr(ctx, "document_id", None)
    if raw is None:
        raise errors.IntegrationError(f"{DELIVERY_NOTE} cancel hook has no document id")
    document_id = raw if isinstance(raw, UUID) else UUID(str(raw))
    connection = engine.tx.connection
    note = await connection.fetchrow(
        "SELECT id, sales_order, stock_entry FROM sales.delivery_note"
        " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
        document_id,
        tenant_id,
    )
    if note is None:
        raise errors.NotFound(f"Unknown {DELIVERY_NOTE} document {document_id}")
    if note["stock_entry"] is not None:
        # Grant-independent read: cancelling the note must find its entry
        # even for roles without a stock read grant; the cancel below
        # still judges the caller's ``cancel`` grant on the entry.
        entry_id = UUID(str(note["stock_entry"]))
        entry = await connection.fetchrow(
            "SELECT docstatus, version FROM inventory.stock_entry"
            " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
            entry_id,
            tenant_id,
        )
        if entry is not None and int(entry["docstatus"]) == 1:
            await cancel_document(
                engine, STOCK_ENTRY, entry_id, {"version": int(entry["version"])}
            )
    order_id = UUID(str(note["sales_order"]))
    status = await connection.fetchval(
        "SELECT status FROM sales.sales_order WHERE id = $1 AND tenant_id = $2",
        order_id,
        tenant_id,
    )
    if status == "Completed":
        remaining = await undelivered_lines(
            connection,
            tenant_id,
            order_id,
            submitted_only=True,
            exclude_note_id=document_id,
        )
        if remaining:
            await connection.execute(
                "UPDATE sales.sales_order SET status = 'To Deliver', modified_at = now()"
                " WHERE id = $1 AND tenant_id = $2",
                order_id,
                tenant_id,
            )
