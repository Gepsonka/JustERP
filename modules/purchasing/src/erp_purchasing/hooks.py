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
quantities under a per-order row lock (authoritative at submit:
``make-receipt`` only pre-checks), refresh the status from the
received aggregate, then post (or, on cancel, cancel) a Receipt
``inventory.StockEntry`` through the engine create/submit services in
the same transaction.

All functions take the request hook context and use its transaction
connection: raising rolls the document back with the side effects, like
the inventory posting hooks.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from erp_core import errors
from erp_core.sdk import (
    Coalesce,
    Ne,
    Table,
    cancel_document,
    submit_document,
    update,
    update_where,
)
from erp_core.services import get_service_registry

from erp_purchasing import approval
from erp_purchasing.totals import (
    compute_line_amount,
    compute_order_totals,
    currency_rule,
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
    "check_order_before_transition",
    "draft_order_status_before_insert",
    "drop_receipt_stock_link_before_insert",
    "guard_order_status_before_update",
    "lock_order",
    "normalize_order_currency",
    "recompute_order_totals_after_insert",
    "recompute_order_totals_after_update",
    "remaining_for_order",
    "reroute_open_orders",
    "reverse_receipt_on_cancel",
    "submit_order_on_submit",
    "submit_receipt_on_submit",
    "validate_order_before_submit",
    "validate_purchasing_settings",
    "validate_receipt_before_submit",
]

#: Entity keys owned by this module.
ORDER: Final = "purchasing.PurchaseOrder"
ORDER_LINE: Final = "purchasing.PurchaseOrderLine"
RECEIPT: Final = "purchasing.PurchaseReceipt"
RECEIPT_LINE: Final = "purchasing.PurchaseReceiptLine"

#: The step that sends an order for approval, as workflow states.
_SENT_FOR_APPROVAL: Final = ("Draft", "Pending Approval")

#: The inventory document receipts post (hard dependency, not a feature).
STOCK_ENTRY: Final = "inventory.StockEntry"
#: Inventory's item lookups (hard dependency, internal service).
ITEMS_SERVICE: Final = "inventory.items"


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


ORDER_TABLE: Final = Table(
    "purchasing.purchase_order",
    columns=(
        "subtotal",
        "tax_total",
        "grand_total",
        "exchange_rate",
        "approval_cents",
        "approval_limit_cents",
        "docstatus",
        "deleted_at",
        "status",
        "version",
        "modified_at",
    ),
)
ORDER_LINE_TABLE: Final = Table(
    "purchasing.purchase_order_line",
    columns=("amount", "rate", "tax_rate", "version", "modified_at"),
)
RECEIPT_TABLE: Final = Table(
    "purchasing.purchase_receipt", columns=("stock_entry", "version", "modified_at")
)


async def _order_lines(connection: Any, *, tenant_id: UUID, order_id: UUID) -> list[dict[str, Any]]:
    """Stored order lines in posting order."""
    rows = await connection.fetch(
        "SELECT id, item, qty, rate, tax_rate"
        " FROM purchasing.purchase_order_line"
        " WHERE tenant_id = $1 AND parent_id = $2 AND parent_field = 'lines'"
        " AND deleted_at IS NULL ORDER BY idx ASC, id ASC",
        tenant_id,
        order_id,
    )
    return [dict(row) for row in rows]


async def lock_order(connection: Any, *, tenant_id: UUID, order_id: UUID) -> None:
    """Take the order's row lock for one receipt submit or cancel.

    Received quantities live as the aggregate over submitted receipts
    (never as stored counters: the kernel's child lifecycle rule freezes
    order lines once the order submits), so concurrent receipts for
    the same order serialize here instead of over-receiving. ``NO KEY``:
    a receipt being drafted holds ``KEY SHARE`` on its order. The lock
    releases at transaction end, covering the whole submit/cancel.
    """
    row = await connection.fetchrow(
        "SELECT id FROM purchasing.purchase_order"
        " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL FOR NO KEY UPDATE",
        order_id,
        tenant_id,
    )
    if row is None:
        raise errors.NotFound(f"Unknown {ORDER} document {order_id}")


async def remaining_for_order(
    connection: Any, *, tenant_id: UUID, order_id: UUID
) -> list[dict[str, Any]]:
    """Per-line remaining quantities: ordered minus submitted receipts.

    The single source of truth for what is still open: each line's
    ``received`` sums the submitted receipts pointing at it, and
    ``remaining`` is what `make-receipt` drafts
    and the submit hook enforces. Draft receipts never count.
    """
    rows = await connection.fetch(
        "SELECT l.id AS id, l.item AS item, l.qty AS qty, l.rate AS rate,"
        " COALESCE(t.received, 0) AS received"
        " FROM purchasing.purchase_order_line l"
        " LEFT JOIN ("
        " SELECT rl.purchase_order_line AS line_ref, SUM(rl.qty) AS received"
        " FROM purchasing.purchase_receipt_line rl"
        " JOIN purchasing.purchase_receipt r"
        " ON r.id = rl.parent_id AND r.tenant_id = rl.tenant_id"
        " WHERE rl.tenant_id = $1 AND r.purchase_order = $2"
        " AND rl.parent_field = 'lines' AND r.docstatus = 1"
        " AND rl.deleted_at IS NULL AND r.deleted_at IS NULL"
        " GROUP BY rl.purchase_order_line"
        " ) t ON t.line_ref = l.id::text"
        " WHERE l.tenant_id = $1 AND l.parent_id = $2 AND l.parent_field = 'lines'"
        " AND l.deleted_at IS NULL ORDER BY l.idx ASC, l.id ASC",
        tenant_id,
        order_id,
    )
    claimed = []
    for row in rows:
        record = dict(row)
        record["remaining"] = to_decimal(record["qty"]) - to_decimal(record["received"])
        claimed.append(record)
    return claimed


async def _apply_order_totals(
    ctx: Any, connection: Any, *, tenant_id: UUID, order_id: UUID, amended: bool = False
) -> dict[str, Any]:
    """Recompute line amounts, header totals and the approval value, and store them.

    Overwrites whatever the client sent: totals are server-side, always.
    ``amended``: the exchange rate was copied from the original, not entered.
    Returns the stored values for the caller to echo into its ``doc``.
    """
    lines = await _order_lines(connection, tenant_id=tenant_id, order_id=order_id)
    header = await connection.fetchrow(
        "SELECT currency_code, exchange_rate FROM purchasing.purchase_order"
        " WHERE id = $1 AND tenant_id = $2",
        order_id,
        tenant_id,
    )
    round_amount = await _order_rounder(ctx, connection, tenant_id=tenant_id, order=header)
    for line in lines:
        amount = compute_line_amount(line, round_amount)
        # Blank rate / tax rate store as 0.
        await update(
            connection,
            ORDER_LINE_TABLE,
            UUID(str(line["id"])),
            {"amount": amount, "rate": Coalesce(0), "tax_rate": Coalesce(0)},
            tenant_id=tenant_id,
        )
    totals = compute_order_totals(lines, round_amount)
    basis = await _approval_basis(
        ctx,
        connection,
        tenant_id=tenant_id,
        order=header,
        lines=lines,
        round_amount=round_amount,
        amended=amended,
    )
    stored = {
        "subtotal": totals.subtotal,
        "tax_total": totals.tax_total,
        "grand_total": totals.grand_total,
        "exchange_rate": basis.exchange_rate,
        "approval_cents": basis.approval_cents,
        "approval_limit_cents": basis.approval_limit_cents,
    }
    await update(connection, ORDER_TABLE, order_id, stored, tenant_id=tenant_id)
    return stored


async def _order_rounder(
    ctx: Any, connection: Any, *, tenant_id: UUID, order: Mapping[str, Any]
) -> Callable[[Decimal], Decimal]:
    """Rounds money like the order's currency does."""
    places, rounding = await currency_rule(
        connection,
        tenant_id=tenant_id,
        features=ctx.features,
        currency=order["currency_code"],
        services=ctx.services,
    )
    return resolve_rounder(ctx.services, places=places, rounding=rounding)


async def _approval_basis(
    ctx: Any,
    connection: Any,
    *,
    tenant_id: UUID,
    order: Mapping[str, Any],
    lines: list[dict[str, Any]],
    round_amount: Callable[[Decimal], Decimal],
    amended: bool = False,
) -> approval.Approval:
    """What the workflow would compare if ``order`` were saved now."""
    settings = await approval.load_settings(connection, tenant_id=tenant_id)
    rate = await approval.order_rate(
        ctx,
        connection,
        tenant_id=tenant_id,
        currency=str(order["currency_code"]),
        base=await approval.base_currency(ctx, connection, tenant_id=tenant_id),
        entered=order["exchange_rate"],
        tolerance=settings.rate_tolerance,
        amended=amended,
    )
    total = approval.positive_total(lines, round_amount)
    return approval.order_approval(total, rate=rate, limit=settings.limit_cents)


async def normalize_order_currency(doc: Any, ctx: Any) -> None:
    """Uppercase the currency; an order that names none is in the base currency."""
    if not isinstance(doc, dict):
        return
    connection, tenant_id, document_id = _request_state(ctx)
    code = str(doc.get("currency_code") or "").strip().upper()
    # Not the metadata default; an amendment keeps the currency it copied.
    if document_id is None and "currency_code" not in ctx.provided_fields:
        code = ""
    if not code:
        code = await approval.base_currency(ctx, connection, tenant_id=tenant_id)
    if re.fullmatch(r"[A-Z]{3}", code) is None:
        raise errors.ValidationError(
            f"Invalid {ORDER} document: currency_code is not ISO 4217",
            field_errors=[
                {"field": "currency_code", "message": "must be three letters (for example USD)"}
            ],
        )
    doc["currency_code"] = code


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
        ctx,
        connection,
        tenant_id=tenant_id,
        order_id=order_id,
        amended=ctx.amended_from is not None,
    )
    if isinstance(doc, dict):
        doc.update(stored)


async def recompute_order_totals_after_update(doc: Any, ctx: Any) -> None:
    """Recompute totals after an order PATCH (lines are final by now).

    Child diffs apply before ``after_update``, so line edits, reorders
    and deletions all land in the recomputed money. Idempotent: a patch
    that never touched the lines rewrites the same values. Totals freeze
    at submit (#278): a PATCH on a submitted order only carries
    ``allow_on_submit`` fields, so rewriting the lines would hit the
    child lifecycle guard (500) — skip when not a draft.
    """
    connection, tenant_id, document_id = _request_state(ctx)
    if document_id is None:
        raise errors.IntegrationError(f"{ORDER} totals hook has no document id")
    docstatus = await connection.fetchval(
        "SELECT docstatus FROM purchasing.purchase_order"
        " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
        document_id,
        tenant_id,
    )
    if docstatus is not None and int(docstatus) != 0:
        return
    stored = await _apply_order_totals(ctx, connection, tenant_id=tenant_id, order_id=document_id)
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
    await _check_approval_basis(
        ctx, connection, tenant_id=tenant_id, order_id=document_id, lines=lines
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
    items = await _items_service(getattr(ctx, "services", None)).items(
        connection, tenant_id=tenant_id, ids=[line["item"] for line in lines]
    )
    for index, line in enumerate(lines):
        if UUID(str(line["item"])) not in items:
            raise errors.ValidationError(
                f"Invalid {ORDER} document: lines[{index}].item points at an unknown item",
                field_errors=[
                    {"field": f"lines[{index}].item", "message": "item is unknown or deleted"}
                ],
            )


async def check_order_before_transition(doc: Any, ctx: Any) -> None:
    """Refuse to send or approve an order whose approval value is outdated.

    Runs before the workflow's condition, which would refuse an order without
    a stored value or limit without saying what to do.
    """
    connection, tenant_id, document_id = _request_state(ctx)
    if document_id is None:
        raise errors.IntegrationError(f"{ORDER} transition hook has no document id")
    if doc["docstatus"] != 1 and (doc["from_state"], doc["to_state"]) != _SENT_FOR_APPROVAL:
        return
    docstatus = await connection.fetchval(
        "SELECT docstatus FROM purchasing.purchase_order WHERE id = $1 AND tenant_id = $2",
        document_id,
        tenant_id,
    )
    if int(docstatus) == 0:  # not a stage after the approval
        lines = await _order_lines(connection, tenant_id=tenant_id, order_id=document_id)
        await _check_approval_basis(
            ctx, connection, tenant_id=tenant_id, order_id=document_id, lines=lines
        )


async def _check_approval_basis(
    ctx: Any, connection: Any, *, tenant_id: UUID, order_id: UUID, lines: list[dict[str, Any]]
) -> None:
    """Refuse an approval that goes by an outdated value, rate or limit.

    The workflow compares what the last save stored. Since then the limit, the
    latest quote or the base currency may have changed, or the order is older
    than the limit. The order is valued again, against today's quote for
    today's base currency. Only a stricter answer now is refused.
    """
    row = await connection.fetchrow(
        "SELECT currency_code, exchange_rate, approval_cents, approval_limit_cents"
        " FROM purchasing.purchase_order WHERE id = $1 AND tenant_id = $2",
        order_id,
        tenant_id,
    )
    value, limit = row["approval_cents"], row["approval_limit_cents"]
    if limit is None:
        raise _outdated("approval_limit_missing")
    if value is not None and value > limit:
        return  # the Director's transition: nothing is stricter
    round_amount = await _order_rounder(ctx, connection, tenant_id=tenant_id, order=row)
    try:
        now = await _approval_basis(
            ctx,
            connection,
            tenant_id=tenant_id,
            order=row,
            lines=lines,
            round_amount=round_amount,
        )
    except errors.ValidationError as exc:
        if value is None:
            raise  # an amendment nobody entered a rate on yet
        raise _outdated("approval_outdated") from exc
    if (
        value is None
        or now.exchange_rate != row["exchange_rate"]
        or now.approval_cents is None
        or now.approval_cents > now.approval_limit_cents
    ):
        raise _outdated("approval_outdated")


_OUTDATED_MESSAGES: Final[Mapping[str, str]] = {
    "approval_outdated": (
        "its value, the exchange rate or the approval limit changed since it was saved."
        " The buyer saves the order again, with the current exchange rate, and sends it for"
        " approval again. Reject an order that already waits, so the buyer can revise it"
    ),
    "approval_limit_missing": (
        "it was saved before orders had an approval limit. The buyer saves it again and sends"
        " it for approval; reject an order that already waits, so the buyer can revise it."
        " Or a Tenant Admin saves the Purchasing Settings, which sets the limit on all open orders"
    ),
}


def _outdated(kind: str) -> errors.ValidationError:
    """No field is named: the form shows neither the value nor the limit."""
    return errors.ValidationError(
        f"{ORDER} cannot be approved: {_OUTDATED_MESSAGES[kind]}",
        code=f"purchasing.error.{kind}",
    )


async def validate_purchasing_settings(doc: Any, ctx: Any) -> None:
    """The limit is an amount up to a trillion, the tolerance at most 50 percent.

    The workflow compares hundredths: a finer limit would be cut off, and an
    order exactly at it would need the Director.
    """
    del ctx
    for field, highest in (("approval_limit", 10**12), ("rate_tolerance_percent", 50)):
        value = doc.get(field) if isinstance(doc, dict) else None
        if value is not None and not 0 <= to_decimal(value) <= highest:
            raise errors.ValidationError(
                f"Invalid {approval.SETTINGS} document: {field} is out of range",
                field_errors=[{"field": field, "message": f"must be between 0 and {highest}"}],
            )
    limit = doc.get("approval_limit") if isinstance(doc, dict) else None
    if limit is not None and to_decimal(limit) * 100 % 1 != 0:
        raise errors.ValidationError(
            f"Invalid {approval.SETTINGS} document: approval_limit has more than two decimals",
            field_errors=[{"field": "approval_limit", "message": "at most two decimals"}],
        )


async def reroute_open_orders(doc: Any, ctx: Any) -> None:
    """Apply a changed limit to every order that is not approved yet."""
    connection, tenant_id, _ = _request_state(ctx)
    limit = doc.get("approval_limit") if isinstance(doc, dict) else None
    await update_where(
        connection,
        ORDER_TABLE,
        {"approval_limit_cents": approval.limit_cents(limit)},
        {
            "docstatus": 0,
            "deleted_at": None,
            "approval_limit_cents": Ne(approval.DIRECTOR_ONLY),
        },
        tenant_id=tenant_id,
    )


def _items_service(services: Any) -> Any:
    """The ``inventory.items`` service (Inventory is a hard dependency).

    ``services`` is the hook's ``ctx.services``, else the process registry.
    """
    registry = services if services is not None else get_service_registry()
    service = registry.optional(ITEMS_SERVICE)
    if service is None:
        raise errors.IntegrationError(f"{ITEMS_SERVICE} is not registered; is Inventory installed?")
    return service


async def draft_order_status_before_insert(doc: Any, ctx: Any) -> None:
    """A new order is Draft; an amendment would copy the Cancelled status (#436)."""
    del ctx
    if isinstance(doc, dict):
        doc["status"] = "Draft"


async def drop_receipt_stock_link_before_insert(doc: Any, ctx: Any) -> None:
    """A new receipt has posted no stock; an amendment would copy the link (#436)."""
    del ctx
    if isinstance(doc, dict):
        doc["stock_entry"] = None


async def guard_order_status_before_update(doc: Any, ctx: Any) -> None:
    """Refuse direct client edits of the fulfillment status.

    ``status`` is engine-managed: the approval submit moves it to
    To Receive and the receipt submit/cancel hooks recompute it — all
    through SQL, never through PATCH — so any PATCH-driven change is
    client-driven and refused. Compares the incoming document against
    the stored row (``before_update`` runs before the platform writes).
    """
    if not isinstance(doc, dict):
        return
    connection, tenant_id, document_id = _request_state(ctx)
    if document_id is None:
        raise errors.IntegrationError(f"{ORDER} status guard has no document id")
    stored = await connection.fetchval(
        "SELECT status FROM purchasing.purchase_order"
        " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
        document_id,
        tenant_id,
    )
    if stored is None:
        raise errors.NotFound(f"Unknown {ORDER} document {document_id}")
    if doc.get("status") != stored:
        raise errors.ValidationError(
            f"Invalid {ORDER} document: status is engine-managed",
            field_errors=[
                {"field": "status", "message": "status moves through receipts, not edits"}
            ],
        )


async def submit_order_on_submit(doc: Any, ctx: Any) -> None:
    """Move an approved order to To Receive (direct submit or Approve)."""
    connection, tenant_id, document_id = _request_state(ctx)
    if document_id is None:
        raise errors.IntegrationError(f"{ORDER} submit hook has no document id")
    await update(
        connection, ORDER_TABLE, document_id, {"status": "To Receive"}, tenant_id=tenant_id
    )
    if isinstance(doc, dict):
        doc["status"] = "To Receive"


async def cancel_order_on_cancel(doc: Any, ctx: Any) -> None:
    """Move a cancelled order to Cancelled (direct cancel or Cancel)."""
    connection, tenant_id, document_id = _request_state(ctx)
    if document_id is None:
        raise errors.IntegrationError(f"{ORDER} cancel hook has no document id")
    await update(connection, ORDER_TABLE, document_id, {"status": "Cancelled"}, tenant_id=tenant_id)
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
) -> tuple[UUID, list[tuple[UUID, UUID, Decimal]]]:
    """Match every receipt line against its order line (authoritative).

    The referenced order line must belong to the receipt's order and
    carry the same item and price (an invoice bills the receipt's), and
    the quantity must fit what is still unreceived. Locks the order, so concurrent submits
    serialize on it instead of over-receiving. Returns the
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
    # Locked before it is judged: a cancel in between must not be missed.
    order = await connection.fetchrow(
        "SELECT id, docstatus, workflow_state, supplier FROM purchasing.purchase_order"
        " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL FOR NO KEY UPDATE",
        order_id,
        tenant_id,
    )
    if order is None:
        raise errors.ValidationError(
            f"Invalid {RECEIPT} document: purchase_order points at an unknown order",
            field_errors=[{"field": "purchase_order", "message": "order is unknown or deleted"}],
        )
    # Not docstatus alone: an order can be submitted without its approval
    # (written directly, or before the workflow was enforced, #410).
    if int(order["docstatus"]) != 1 or order[
        "workflow_state"
    ] not in await approval.approved_states(connection, tenant_id=tenant_id):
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
        for row in await remaining_for_order(connection, tenant_id=tenant_id, order_id=order_id)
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
        price = to_decimal(source["rate"] or 0)
        if line["rate"] is not None and to_decimal(line["rate"]) != price:
            raise errors.ValidationError(
                f"Invalid {RECEIPT} document: {where}.rate differs from the price {price:f} on the"
                " order. Leave it empty or enter the order's price",
                field_errors=[
                    {"field": f"{where}.rate", "message": f"must be the order's price {price:f}"}
                ],
                code="purchasing.error.receipt_price",
                params={"line": index + 1, "price": f"{price:f}"},
            )
        qty = to_decimal(line["qty"])
        if qty <= 0:
            raise errors.ValidationError(
                f"Invalid {RECEIPT} document: {where}.qty must be positive",
                field_errors=[{"field": f"{where}.qty", "message": "qty must be positive"}],
            )
        remaining = to_decimal(source["remaining"])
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
    connection: Any,
    *,
    tenant_id: UUID,
    order_id: UUID,
    delta: dict[UUID, Decimal] | None = None,
) -> str:
    """Recompute the fulfillment status from the received aggregate.

    Completed once every line is fully received, else To Receive. The
    caller holds the order lock, so the read-and-set is atomic.
    ``delta`` adjusts for the in-flight receipt the aggregate cannot
    see yet: submitting adds its lines (the receipt is still a draft
    here), cancelling subtracts them (it is still submitted here). A
    cancelled order keeps Cancelled: receipts draining after a cancel
    must not resurrect its fulfillment state.
    """
    docstatus = await connection.fetchval(
        "SELECT docstatus FROM purchasing.purchase_order"
        " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
        order_id,
        tenant_id,
    )
    if docstatus is None or int(docstatus) != 1:
        row = await connection.fetchrow(
            "SELECT status FROM purchasing.purchase_order WHERE id = $1 AND tenant_id = $2",
            order_id,
            tenant_id,
        )
        return str(row["status"]) if row is not None else "Cancelled"
    remaining = await remaining_for_order(connection, tenant_id=tenant_id, order_id=order_id)
    adjustments = delta or {}
    still_open = any(
        to_decimal(line["remaining"]) - to_decimal(adjustments.get(UUID(str(line["id"])), 0)) > 0
        for line in remaining
    )
    status = "To Receive" if still_open else "Completed"
    await update(connection, ORDER_TABLE, order_id, {"status": status}, tenant_id=tenant_id)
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
    await _claim_receipt_lines(connection, tenant_id=tenant_id, receipt=receipt, lines=lines)


async def submit_receipt_on_submit(doc: Any, ctx: Any) -> None:
    """Refresh the order status, then post the Receipt stock entry.

    Re-validates the claims authoritatively (a draft outlives its
    order: a concurrent receipt may have consumed the remainder
    since), refreshes the order status from the received aggregate,
    then creates and submits the ``inventory.StockEntry`` through the
    engine services and links it back on the receipt — all in the
    receipt's transaction. The caller needs the inventory
    create/submit grants on top of the purchase ones: submitting a
    receipt is a stock posting, so it fails with 403, not silent
    stock, without them.
    """
    connection, tenant_id, document_id = _request_state(ctx)
    if document_id is None:
        raise errors.IntegrationError(f"{RECEIPT} submit hook has no document id")
    receipt = await _receipt_row(connection, tenant_id=tenant_id, receipt_id=document_id)
    lines = await _receipt_lines(connection, tenant_id=tenant_id, receipt_id=document_id)
    order_id, claims = await _claim_receipt_lines(
        connection, tenant_id=tenant_id, receipt=receipt, lines=lines
    )
    await _refresh_order_status(
        connection,
        tenant_id=tenant_id,
        order_id=order_id,
        delta={source_id: qty for source_id, _, qty in claims},
    )
    warehouse = UUID(str(receipt["warehouse"]))
    created = await ctx.insert(
        STOCK_ENTRY,
        {
            "entry_type": "Receipt",
            "posting_date": receipt["posting_date"],
            "remarks": f"Purchase receipt {document_id}",
            "lines": [
                {"item": item_id, "qty": qty, "target_warehouse": warehouse}
                for _, item_id, qty in claims
            ],
        },
    )
    await submit_document(
        ctx.engine,
        STOCK_ENTRY,
        UUID(str(created["id"])),
        {"version": int(created["version"])},
        skip_workflow="stock entry posted by a submitted purchase receipt",
    )
    await update(
        connection,
        RECEIPT_TABLE,
        document_id,
        {"stock_entry": UUID(str(created["id"]))},
        tenant_id=tenant_id,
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
    try:
        order_id = UUID(str(receipt["purchase_order"]))
    except (ValueError, TypeError, AttributeError) as exc:
        raise errors.IntegrationError(f"{RECEIPT} {document_id} has no usable order link") from exc
    await lock_order(connection, tenant_id=tenant_id, order_id=order_id)
    lines = await _receipt_lines(connection, tenant_id=tenant_id, receipt_id=document_id)
    given_back = {
        UUID(str(line["purchase_order_line"])): -to_decimal(line["qty"]) for line in lines
    }
    await _refresh_order_status(
        connection, tenant_id=tenant_id, order_id=order_id, delta=given_back
    )
    if receipt.get("stock_entry") is None:
        raise errors.IntegrationError(f"{RECEIPT} {document_id} has no posted stock entry")
    entry = await ctx.get(STOCK_ENTRY, receipt["stock_entry"])
    await cancel_document(
        ctx.engine,
        STOCK_ENTRY,
        UUID(str(entry["id"])),
        {"version": int(entry["version"])},
        skip_workflow="stock entry reversed by a cancelled purchase receipt",
    )
