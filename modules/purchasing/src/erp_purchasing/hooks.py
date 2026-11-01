"""Purchasing lifecycle hooks: server-side totals and receipt posting (issue #49).

Order totals run in ``after_insert`` / ``after_update`` — the earliest
points with database-visible lines (the write path validates the parent
before its child rows exist, so no validate-time code ever sees the
final line set; see ``totals``). Every order write recomputes each line
``amount`` and the header totals in :class:`~decimal.Decimal` and
overwrites what the client sent, so totals are always server-side.

Submit and cancel hooks move the fulfillment ``status`` (Draft, then
To Receive on approval, Completed once fully received, Cancelled).
Receipt hooks validate each line against the order's remaining
quantities under row locks (authoritative at submit: ``make-receipt``
only pre-checks), move ``received_qty``, then post (or, on cancel,
cancel) a Receipt ``inventory.StockEntry`` through the engine
create/submit services in the same transaction.

All functions take the request hook context and use its transaction
connection: raising rolls the document back with the side effects, like
the inventory posting hooks.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from erp_api.resource.lifecycle import cancel_document, submit_document
from erp_core import errors

from erp_purchasing.totals import (
    compute_line_amount,
    compute_order_totals,
    resolve_rounder,
    to_decimal,
)

__all__ = [
    "ORDER",
    "ORDER_LINE",
    "RECEIPT",
    "RECEIPT_LINE",
    "STOCK_ENTRY",
    "cancel_order_on_cancel",
    "recompute_order_totals_after_insert",
    "recompute_order_totals_after_update",
    "reverse_receipt_on_cancel",
    "submit_order_on_submit",
    "submit_receipt_on_submit",
    "validate_order_before_submit",
    "validate_receipt_before_submit",
]

#: Entity keys owned by this module.
ORDER: Final = "purchasing.PurchaseOrder"
ORDER_LINE: Final = "purchasing.PurchaseOrderLine"
RECEIPT: Final = "purchasing.PurchaseReceipt"
RECEIPT_LINE: Final = "purchasing.PurchaseReceiptLine"

#: The inventory document receipts post (hard dependency, not a feature).
STOCK_ENTRY: Final = "inventory.StockEntry"


def _request_state(ctx: Any) -> tuple[Any, UUID, UUID | None]:
    """Connection, tenant and document id from a request hook context.

    Hooks run inside the request transaction (``ARCHITECTURE.md`` §10.3),
    so the engine connection keeps the totals, tracking and stock writes
    in the document's transaction. Anything else is a wiring bug with a
    clear message, never a silent second transaction.
    """
    engine = getattr(ctx, "engine", None)
    connection = getattr(engine, "tx", None)
    connection = getattr(connection, "connection", None)
    if connection is None:
        raise errors.IntegrationError("purchasing hooks need the request transaction connection")
    try:
        tenant_id = UUID(str(ctx.tenant_id))
    except (ValueError, TypeError, AttributeError) as exc:
        raise errors.IntegrationError("purchasing hooks need a tenant-scoped context") from exc
    raw_document = getattr(ctx, "document_id", None)
    document_id = UUID(str(raw_document)) if raw_document is not None else None
    return connection, tenant_id, document_id


async def _order_id_by_name(connection: Any, *, tenant_id: UUID, name: str) -> UUID:
    """Parent id for an ``after_insert`` hook (the context has no id yet).

    Names come from the order naming series (unique per tenant), so the
    just-inserted row is unambiguous in this transaction.
    """
    row_id = await connection.fetchval(
        "SELECT id FROM purchasing.purchase_order"
        " WHERE tenant_id = $1 AND name = $2 AND deleted_at IS NULL",
        tenant_id,
        name,
    )
    if row_id is None:
        raise errors.IntegrationError(f"{ORDER} totals hook cannot find order {name!r}")
    return UUID(str(row_id))


async def _order_lines(
    connection: Any, *, tenant_id: UUID, order_id: UUID, lock: bool = False
) -> list[dict[str, Any]]:
    """Stored order lines in posting order, optionally locked for update."""
    query = (
        "SELECT id, item, qty, rate, tax_rate, received_qty"
        " FROM purchasing.purchase_order_line"
        " WHERE tenant_id = $1 AND parent_id = $2 AND parent_field = 'lines'"
        " AND deleted_at IS NULL ORDER BY idx ASC, id ASC"
    )
    if lock:
        query += " FOR UPDATE"
    return [dict(row) for row in await connection.fetch(query, tenant_id, order_id)]


async def _apply_order_totals(
    connection: Any, *, tenant_id: UUID, order_id: UUID, services: Any
) -> dict[str, Decimal | int]:
    """Recompute line amounts plus header totals and store them.

    Overwrites whatever the client sent: totals are server-side, always.
    Returns the stored money for the caller to echo into its ``doc``.
    """
    lines = await _order_lines(connection, tenant_id=tenant_id, order_id=order_id)
    round_amount = resolve_rounder(services)
    for line in lines:
        amount = compute_line_amount(line, round_amount)
        await connection.execute(
            "UPDATE purchasing.purchase_order_line SET amount = $1"
            " WHERE id = $2 AND tenant_id = $3",
            amount,
            UUID(str(line["id"])),
            tenant_id,
        )
    totals = compute_order_totals(lines, round_amount)
    await connection.execute(
        "UPDATE purchasing.purchase_order"
        " SET subtotal = $1, tax_total = $2, grand_total = $3, approval_cents = $4"
        " WHERE id = $5 AND tenant_id = $6",
        totals.subtotal,
        totals.tax_total,
        totals.grand_total,
        totals.approval_cents,
        order_id,
        tenant_id,
    )
    return {
        "subtotal": totals.subtotal,
        "tax_total": totals.tax_total,
        "grand_total": totals.grand_total,
        "approval_cents": totals.approval_cents,
    }


async def recompute_order_totals_after_insert(doc: Any, ctx: Any) -> None:
    """Store server-side totals for a newly created order (same transaction).

    ``after_insert`` is the earliest point with database-visible lines;
    the response re-reads the row, so list views and the approval
    threshold see computed money from the first read on.
    """
    connection, tenant_id, _ = _request_state(ctx)
    name = doc.get("name") if isinstance(doc, dict) else None
    if not isinstance(name, str) or not name:
        raise errors.IntegrationError(f"{ORDER} totals hook has no document name")
    order_id = await _order_id_by_name(connection, tenant_id=tenant_id, name=name)
    stored = await _apply_order_totals(
        connection, tenant_id=tenant_id, order_id=order_id, services=ctx.services
    )
    if isinstance(doc, dict):
        doc.update(stored)


async def recompute_order_totals_after_update(doc: Any, ctx: Any) -> None:
    """Recompute totals after an order PATCH (lines are final by now).

    Child diffs apply before ``after_update``, so line edits, reorders
    and deletions all land in the recomputed money. Idempotent: a patch
    that never touched the lines rewrites the same values.
    """
    connection, tenant_id, document_id = _request_state(ctx)
    if document_id is None:
        raise errors.IntegrationError(f"{ORDER} totals hook has no document id")
    stored = await _apply_order_totals(
        connection, tenant_id=tenant_id, order_id=document_id, services=ctx.services
    )
    if isinstance(doc, dict):
        doc.update(stored)


async def validate_order_before_submit(doc: Any, ctx: Any) -> None:
    """Refuse to submit an empty order or one whose masters are gone.

    A draft outlives its masters, so submit re-checks the supplier link
    live (present and enabled) and every line's item (present): submit
    refuses what the write path once accepted, like inventory's submit.
    """
    del doc
    connection, tenant_id, document_id = _request_state(ctx)
    if document_id is None:
        raise errors.IntegrationError(f"{ORDER} submit hook has no document id")
    lines = await _order_lines(connection, tenant_id=tenant_id, order_id=document_id)
    if not lines:
        raise errors.ValidationError(
            f"{ORDER} needs at least one line to submit",
            field_errors=[{"field": "lines", "message": "at least one line is required"}],
        )
    supplier_id = await connection.fetchval(
        "SELECT supplier FROM purchasing.purchase_order"
        " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
        document_id,
        tenant_id,
    )
    supplier = (
        await connection.fetchrow(
            "SELECT disabled FROM purchasing.supplier"
            " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
            supplier_id,
            tenant_id,
        )
        if supplier_id is not None
        else None
    )
    if supplier is None:
        raise errors.ValidationError(
            f"Invalid {ORDER} document: supplier points at an unknown supplier",
            field_errors=[{"field": "supplier", "message": "supplier is unknown or deleted"}],
        )
    if bool(supplier["disabled"]):
        raise errors.ValidationError(
            f"Invalid {ORDER} document: supplier is disabled",
            field_errors=[{"field": "supplier", "message": "supplier is disabled"}],
        )
    for index, line in enumerate(lines):
        item = await connection.fetchrow(
            "SELECT 1 FROM inventory.item"
            " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
            UUID(str(line["item"])),
            tenant_id,
        )
        if item is None:
            raise errors.ValidationError(
                f"Invalid {ORDER} document: lines[{index}].item points at an unknown item",
                field_errors=[
                    {"field": f"lines[{index}].item", "message": "item is unknown or deleted"}
                ],
            )


async def submit_order_on_submit(doc: Any, ctx: Any) -> None:
    """Move an approved order to To Receive (direct submit or Approve)."""
    connection, tenant_id, document_id = _request_state(ctx)
    if document_id is None:
        raise errors.IntegrationError(f"{ORDER} submit hook has no document id")
    await connection.execute(
        "UPDATE purchasing.purchase_order SET status = 'To Receive'"
        " WHERE id = $1 AND tenant_id = $2",
        document_id,
        tenant_id,
    )
    if isinstance(doc, dict):
        doc["status"] = "To Receive"


async def cancel_order_on_cancel(doc: Any, ctx: Any) -> None:
    """Move a cancelled order to Cancelled (direct cancel or Cancel)."""
    connection, tenant_id, document_id = _request_state(ctx)
    if document_id is None:
        raise errors.IntegrationError(f"{ORDER} cancel hook has no document id")
    await connection.execute(
        "UPDATE purchasing.purchase_order SET status = 'Cancelled'"
        " WHERE id = $1 AND tenant_id = $2",
        document_id,
        tenant_id,
    )
    if isinstance(doc, dict):
        doc["status"] = "Cancelled"


# ---------------------------------------------------------------------------
# Purchase Receipt: validate, track, post stock
# ---------------------------------------------------------------------------


async def _receipt_row(connection: Any, *, tenant_id: UUID, receipt_id: UUID) -> dict[str, Any]:
    """Load the receipt header tenant-scoped (404 for foreign rows)."""
    row = await connection.fetchrow(
        "SELECT id, supplier, purchase_order, posting_date, warehouse, stock_entry"
        " FROM purchasing.purchase_receipt"
        " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
        receipt_id,
        tenant_id,
    )
    if row is None:
        raise errors.NotFound(f"Unknown {RECEIPT} document {receipt_id}")
    return dict(row)


async def _receipt_lines(
    connection: Any, *, tenant_id: UUID, receipt_id: UUID
) -> list[dict[str, Any]]:
    """Stored receipt lines in entry order."""
    rows = await connection.fetch(
        "SELECT id, item, qty, purchase_order_line, rate"
        " FROM purchasing.purchase_receipt_line"
        " WHERE tenant_id = $1 AND parent_id = $2 AND parent_field = 'lines'"
        " AND deleted_at IS NULL ORDER BY idx ASC, id ASC",
        tenant_id,
        receipt_id,
    )
    return [dict(row) for row in rows]


async def _claim_receipt_lines(
    connection: Any,
    *,
    tenant_id: UUID,
    receipt: dict[str, Any],
    lines: list[dict[str, Any]],
    lock: bool,
) -> tuple[UUID, list[tuple[UUID, UUID, Decimal]]]:
    """Match every receipt line against its order line (authoritative).

    The referenced order line must belong to the receipt's order and
    carry the same item, and the quantity must fit what is still
    unreceived. Locks the order lines when asked so concurrent submits
    serialize on the same rows instead of over-receiving. Returns the
    order id plus ``(order line id, item id, qty)`` claims.
    """
    if not lines:
        raise errors.ValidationError(
            f"{RECEIPT} needs at least one line to submit",
            field_errors=[{"field": "lines", "message": "at least one line is required"}],
        )
    try:
        order_id = UUID(str(receipt["purchase_order"]))
    except (ValueError, TypeError, AttributeError) as exc:
        raise errors.ValidationError(
            f"Invalid {RECEIPT} document: purchase_order is not a valid id",
            field_errors=[{"field": "purchase_order", "message": "not a valid id"}],
        ) from exc
    order = await connection.fetchrow(
        "SELECT id, docstatus, supplier FROM purchasing.purchase_order"
        " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
        order_id,
        tenant_id,
    )
    if order is None:
        raise errors.ValidationError(
            f"Invalid {RECEIPT} document: purchase_order points at an unknown order",
            field_errors=[{"field": "purchase_order", "message": "order is unknown or deleted"}],
        )
    if int(order["docstatus"]) != 1:
        raise errors.ValidationError(
            f"Invalid {RECEIPT} document: the purchase order is not approved",
            field_errors=[{"field": "purchase_order", "message": "only approved orders receive"}],
        )
    if str(receipt["supplier"]) != str(order["supplier"]):
        raise errors.ValidationError(
            f"Invalid {RECEIPT} document: supplier differs from the order's supplier",
            field_errors=[{"field": "supplier", "message": "must match the order's supplier"}],
        )
    order_lines = {
        UUID(str(row["id"])): row
        for row in await _order_lines(
            connection, tenant_id=tenant_id, order_id=order_id, lock=lock
        )
    }
    claims: list[tuple[UUID, UUID, Decimal]] = []
    for index, line in enumerate(lines):
        where = f"lines[{index}]"
        try:
            source_id = UUID(str(line["purchase_order_line"]))
        except (ValueError, TypeError, AttributeError) as exc:
            raise errors.ValidationError(
                f"Invalid {RECEIPT} document: {where}.purchase_order_line is not a valid id",
                field_errors=[
                    {
                        "field": f"{where}.purchase_order_line",
                        "message": "order line is not a valid id",
                    }
                ],
            ) from exc
        source = order_lines.get(source_id)
        if source is None:
            raise errors.ValidationError(
                f"Invalid {RECEIPT} document:"
                f" {where}.purchase_order_line is not a line of this order",
                field_errors=[
                    {
                        "field": f"{where}.purchase_order_line",
                        "message": "order line is not part of this order",
                    }
                ],
            )
        if str(line["item"]) != str(source["item"]):
            raise errors.ValidationError(
                f"Invalid {RECEIPT} document: {where}.item differs from the order line's item",
                field_errors=[
                    {"field": f"{where}.item", "message": "must match the order line's item"}
                ],
            )
        qty = to_decimal(line["qty"])
        if qty <= 0:
            raise errors.ValidationError(
                f"Invalid {RECEIPT} document: {where}.qty must be positive",
                field_errors=[{"field": f"{where}.qty", "message": "qty must be positive"}],
            )
        remaining = to_decimal(source["qty"]) - to_decimal(source["received_qty"])
        if qty > remaining:
            raise errors.ValidationError(
                f"Invalid {RECEIPT} document:"
                f" {where} receives {qty} but only {remaining} is still open",
                field_errors=[
                    {"field": f"{where}.qty", "message": f"only {remaining} is still open"}
                ],
            )
        claims.append((source_id, UUID(str(line["item"])), qty))
    return order_id, claims


async def _refresh_order_status(
    connection: Any, *, tenant_id: UUID, order_id: UUID
) -> str:
    """Recompute the fulfillment status from received quantities.

    Completed once every line is fully received, else To Receive. The
    caller holds the order-line locks, so the read-and-set is atomic.
    """
    open_lines = await connection.fetchval(
        "SELECT COUNT(*) FROM purchasing.purchase_order_line"
        " WHERE tenant_id = $1 AND parent_id = $2 AND parent_field = 'lines'"
        " AND deleted_at IS NULL AND received_qty < qty",
        tenant_id,
        order_id,
    )
    status = "To Receive" if int(open_lines or 0) > 0 else "Completed"
    await connection.execute(
        "UPDATE purchasing.purchase_order SET status = $1 WHERE id = $2 AND tenant_id = $3",
        status,
        order_id,
        tenant_id,
    )
    return status


async def validate_receipt_before_submit(doc: Any, ctx: Any) -> None:
    """Refuse a receipt whose lines do not fit the order's remaining quantities.

    Runs before anything posts, under the same row locks the submit
    itself takes, so the refusal names the problem while concurrent
    submits serialize behind this transaction.
    """
    del doc
    connection, tenant_id, document_id = _request_state(ctx)
    if document_id is None:
        raise errors.IntegrationError(f"{RECEIPT} submit hook has no document id")
    receipt = await _receipt_row(connection, tenant_id=tenant_id, receipt_id=document_id)
    lines = await _receipt_lines(connection, tenant_id=tenant_id, receipt_id=document_id)
    await _claim_receipt_lines(connection, tenant_id=tenant_id, receipt=receipt, lines=lines, lock=True)


async def submit_receipt_on_submit(doc: Any, ctx: Any) -> None:
    """Track quantities, then post the Receipt stock entry (same transaction).

    Re-validates the claims authoritatively (a draft outlives its order:
    a concurrent receipt may have consumed the remainder since), moves
    ``received_qty`` and the order status, then creates and submits the
    ``inventory.StockEntry`` through the engine services and links it
    back on the receipt. The caller needs the inventory create/submit
    grants on top of the purchase ones — submitting a receipt is a stock
    posting, so it fails with 403, not silent stock, without them.
    """
    connection, tenant_id, document_id = _request_state(ctx)
    if document_id is None:
        raise errors.IntegrationError(f"{RECEIPT} submit hook has no document id")
    receipt = await _receipt_row(connection, tenant_id=tenant_id, receipt_id=document_id)
    lines = await _receipt_lines(connection, tenant_id=tenant_id, receipt_id=document_id)
    order_id, claims = await _claim_receipt_lines(
        connection, tenant_id=tenant_id, receipt=receipt, lines=lines, lock=True
    )
    for source_id, _, qty in claims:
        await connection.execute(
            "UPDATE purchasing.purchase_order_line"
            " SET received_qty = received_qty + $1"
            " WHERE id = $2 AND tenant_id = $3",
            qty,
            source_id,
            tenant_id,
        )
    await _refresh_order_status(connection, tenant_id=tenant_id, order_id=order_id)
    warehouse = UUID(str(receipt["warehouse"]))
    created = await ctx.insert(
        STOCK_ENTRY,
        {
            "entry_type": "Receipt",
            "posting_date": receipt["posting_date"],
            "remarks": f"Purchase receipt {receipt_id}",
            "lines": [
                {"item": item_id, "qty": qty, "target_warehouse": warehouse}
                for _, item_id, qty in claims
            ],
        },
    )
    await submit_document(
        ctx.engine, STOCK_ENTRY, UUID(str(created["id"])), {"version": int(created["version"])}
    )
    await connection.execute(
        "UPDATE purchasing.purchase_receipt SET stock_entry = $1"
        " WHERE id = $2 AND tenant_id = $3",
        UUID(str(created["id"])),
        document_id,
        tenant_id,
    )
    if isinstance(doc, dict):
        doc["stock_entry"] = str(created["id"])


async def reverse_receipt_on_cancel(doc: Any, ctx: Any) -> None:
    """Give the quantities back and cancel the posted stock entry.

    Runs before the platform marks the receipt cancelled (the linked
    entry is still submitted here, which is exactly what its cancel
    needs). A reversal that would drive a Bin negative is refused by the
    ledger, and the whole cancel — receipt included — rolls back, so a
    failed cancel never leaves stock without its receipt.
    """
    del doc
    connection, tenant_id, document_id = _request_state(ctx)
    if document_id is None:
        raise errors.IntegrationError(f"{RECEIPT} cancel hook has no document id")
    receipt = await _receipt_row(connection, tenant_id=tenant_id, receipt_id=document_id)
    lines = await _receipt_lines(connection, tenant_id=tenant_id, receipt_id=document_id)
    try:
        order_id = UUID(str(receipt["purchase_order"]))
    except (ValueError, TypeError, AttributeError) as exc:
        raise errors.IntegrationError(f"{RECEIPT} {document_id} has no usable order link") from exc
    await _order_lines(connection, tenant_id=tenant_id, order_id=order_id, lock=True)
    for line in lines:
        try:
            source_id = UUID(str(line["purchase_order_line"]))
        except (ValueError, TypeError, AttributeError) as exc:
            raise errors.IntegrationError(
                f"{RECEIPT} {document_id} has no usable order line link"
            ) from exc
        decreased = await connection.fetchval(
            "UPDATE purchasing.purchase_order_line"
            " SET received_qty = received_qty - $1"
            " WHERE id = $2 AND tenant_id = $3 AND deleted_at IS NULL"
            " RETURNING received_qty",
            to_decimal(line["qty"]),
            source_id,
            tenant_id,
        )
        if decreased is None:
            raise errors.IntegrationError(
                f"{RECEIPT} {document_id} points at a missing order line"
            )
        if to_decimal(decreased) < 0:
            raise errors.IntegrationError(
                f"{RECEIPT} {document_id} would drive an order line negative"
            )
    await _refresh_order_status(connection, tenant_id=tenant_id, order_id=order_id)
    if receipt.get("stock_entry") is None:
        raise errors.IntegrationError(f"{RECEIPT} {document_id} has no posted stock entry")
    entry = await ctx.get(STOCK_ENTRY, receipt["stock_entry"])
    await cancel_document(
        ctx.engine, STOCK_ENTRY, UUID(str(entry["id"])), {"version": int(entry["version"])}
    )
