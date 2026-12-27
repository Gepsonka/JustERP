"""Purchasing module API routers (issue #49).

``router`` holds the module's custom endpoints; the API mounts it under
``/api/v1/m/purchasing`` plus the stable ``api_prefix``
(``/api/v1/purchasing``) with the router-level auth, tenant, rate-limit
and enablement guard, so each route below only declares its own grant
(``ARCHITECTURE.md`` §9.11, §10.6).

``POST /orders/{id}/make-receipt`` drafts a Purchase Receipt for the
not-yet-received quantities of an Approved order (partial receipts
allowed): the single write path creates the receipt, so grants,
validation, audit and the outbox behave exactly like the generic API.
The quantities only move when the receipt submits — the submit hook
re-checks the remainder authoritatively — so a draft never promises
stock, and a fully received order answers 409 instead of drafting an
empty receipt.

``GET /orders/{id}/related`` sums up the supplier's other recent orders,
for whoever approves this one.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Any
from uuid import UUID

from erp_core import errors
from erp_core.deps import CurrentContext, RequestContext, TransactionContext
from erp_core.permissions import require_permission
from erp_core.sdk import (
    EngineHandle,
    EngineRegistries,
    create_document,
    ensure_document_right,
    get_engine_registries,
    list_documents,
    read_document,
)
from erp_core.sdk.http import repeat_safe
from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

from erp_purchasing.approval import approved_states, base_currency
from erp_purchasing.hooks import remaining_for_order
from erp_purchasing.receipt_drafts import ReceiptDrafts
from erp_purchasing.totals import to_decimal

ORDER = "purchasing.PurchaseOrder"
RECEIPT = "purchasing.PurchaseReceipt"

#: How far back an approver sees the supplier's other orders.
RELATED_DAYS = 30

#: How many of them are read at most.
RELATED_LIMIT = 100

#: States of an order that is not on its way to the supplier.
NOT_SENT = ["Draft", "Rejected"]

RegistriesContext = Annotated[EngineRegistries, Depends(get_engine_registries)]

#: Module router with paths relative to the mount point (``ARCHITECTURE.md``
#: §10.6): authentication, tenant scoping, rate limits and the per-tenant
#: enablement guard come from the mount itself, so routes only declare
#: their permission grants.
router = APIRouter()


def _engine(
    ctx: RequestContext, tx: TransactionContext, registries: EngineRegistries
) -> EngineHandle:
    """Engine handle for module routes (same shape as the generic routes)."""
    return EngineHandle(
        tx=tx,
        registries=registries,
        tenant_id=UUID(ctx.tenant_id),
        user_id=UUID(ctx.user_id),
        roles=tuple(ctx.roles),
    )


class MakeReceiptLine(BaseModel):
    """One requested receipt quantity, against one order line."""

    model_config = ConfigDict(extra="forbid")

    purchase_order_line: UUID = Field(description="Order line id to receive against")
    qty: Decimal = Field(gt=0, description="Quantity to receive (over-receipt is refused)")


class MakeReceiptRequest(BaseModel):
    """Options for ``POST /orders/{id}/make-receipt``.

    Omit ``lines`` to receive everything still open; pass explicit lines
    for a partial receipt. The warehouse is required: orders carry no
    warehouse, so the call names where the goods land.
    """

    model_config = ConfigDict(extra="forbid")

    warehouse: UUID | None = Field(default=None, description="Target warehouse for the receipt")
    posting_date: date | None = Field(default=None, description="Receipt date (default today)")
    lines: list[MakeReceiptLine] | None = Field(
        default=None, description="Partial receipt lines (default: all remaining)"
    )


class MadeRef(BaseModel):
    """Pointer to one document read or created by the action."""

    id: UUID = Field(description="Document id")
    name: str = Field(description="Document name (naming-series value)")
    version: int = Field(description="Document version for the next write")


class MakeReceiptResponse(BaseModel):
    """The drafted receipt plus the order it receives against."""

    receipt: MadeRef = Field(description="The created draft receipt")
    order: MadeRef = Field(description="The approved order being received")


async def _read_order(engine: EngineHandle, order_id: UUID) -> dict[str, Any]:
    """The order, approved and one the caller may write; refused otherwise."""
    order = await read_document(engine, ORDER, order_id)
    await ensure_document_right(engine, ORDER, "write", order)
    if int(order.get("docstatus", 0)) != 1 or order.get(
        "workflow_state"
    ) not in await approved_states(engine.tx.connection, tenant_id=engine.tenant_id):
        raise errors.ValidationError(
            f"{ORDER} {order['name']} is not approved",
            field_errors=[{"field": "purchase_order", "message": "only approved orders receive"}],
        )
    return order


@router.post(
    "/orders/{order_id}/make-receipt",
    response_model=MakeReceiptResponse,
    status_code=201,
    summary="Draft a receipt for an approved order",
    operation_id="purchasing_order_make_receipt",
    responses={
        400: {"description": "Order not approved, over-receipt, or bad options"},
        403: {"description": "No read grant on orders, or no write grant on this order"},
        404: {"description": "Unknown order in this tenant"},
        409: {"description": "Order already fully received"},
    },
)
@repeat_safe
async def make_receipt(
    order_id: UUID,
    body: MakeReceiptRequest,
    ctx: Annotated[RequestContext, Depends(require_permission(ORDER, "read"))],
    tx: TransactionContext,
    registries: RegistriesContext,
) -> MakeReceiptResponse:
    """Draft one receipt for the open quantities of an Approved order.

    The ``read`` grant on orders gates the route; the order itself loads
    through the generic read (record rules apply, so another tenant's
    order reads as 404), and the caller's ``write`` grant is judged
    against the loaded document — a Purchase User with an owner-only
    write grant receives only their own orders (403 otherwise). The
    receipt is created through the single write path, so the receipt
    ``create`` grant, validation, the audit trail and the outbox apply
    unchanged; the remainder is pre-checked here for a clear error, and
    the submit hook enforces it authoritatively.
    """
    engine = _engine(ctx, tx, registries)
    # Only an order this caller can receive is locked, and it is read again
    # once the lock is there (issue #456).
    await _read_order(engine, order_id)
    drafts = await ReceiptDrafts.load(engine, order_id)
    order = await _read_order(engine, order_id)

    stored = await remaining_for_order(tx.connection, tenant_id=engine.tenant_id, order_id=order_id)
    open_lines: dict[UUID, dict[str, Any]] = {
        UUID(str(row["id"])): {
            "item": UUID(str(row["item"])),
            "rate": to_decimal(row["rate"] or 0),
            "remaining": drafts.left(UUID(str(row["id"])), to_decimal(row["remaining"])),
        }
        for row in stored
    }
    if body.lines is None:
        wanted: list[tuple[UUID, UUID, Decimal, Decimal]] = [
            (line_id, info["item"], info["remaining"], info["rate"])
            for line_id, info in open_lines.items()
            if info["remaining"] > 0
        ]
    else:
        wanted = []
        for index, requested in enumerate(body.lines):
            info = open_lines.get(requested.purchase_order_line)
            if info is None:
                raise errors.ValidationError(
                    f"Invalid {ORDER} document: lines[{index}] is not a line of this order",
                    field_errors=[
                        {
                            "field": f"lines[{index}].purchase_order_line",
                            "message": "order line is not part of this order",
                        }
                    ],
                )
            if requested.qty > info["remaining"]:
                raise errors.ValidationError(
                    f"Invalid {ORDER} document:"
                    f" lines[{index}] receives {requested.qty}"
                    f" but only {info['remaining']} is still open",
                    field_errors=[
                        {
                            "field": f"lines[{index}].qty",
                            "code": "purchasing.error.only_left",
                            "message": f"only {info['remaining']} is still open",
                        }
                    ],
                    code="purchasing.error.over_received",
                    params={
                        "left": f"{info['remaining'].normalize():f}",
                        **await drafts.in_the_way(requested.purchase_order_line),
                    },
                )
            wanted.append(
                (requested.purchase_order_line, info["item"], requested.qty, info["rate"])
            )
    if not wanted:
        conflict = await drafts.nothing_left(order)
        conflict.details["order"] = {"id": str(order["id"])}
        raise conflict

    if body.warehouse is None:
        raise errors.ValidationError(
            f"Invalid {ORDER} document: make-receipt needs a target warehouse",
            field_errors=[{"field": "warehouse", "message": "a target warehouse is required"}],
        )
    receipt = await create_document(
        engine,
        RECEIPT,
        {
            "supplier": order["supplier"],
            "purchase_order": order["id"],
            "posting_date": body.posting_date or date.today(),
            "warehouse": body.warehouse,
            "lines": [
                {
                    "item": item_id,
                    "qty": qty,
                    "purchase_order_line": str(line_id),
                    "rate": rate,
                }
                for line_id, item_id, qty, rate in wanted
            ],
        },
    )
    return MakeReceiptResponse(
        receipt=MadeRef(id=receipt["id"], name=receipt["name"], version=receipt["version"]),
        order=MadeRef(id=order["id"], name=order["name"], version=order["version"]),
    )


class RelatedOrdersResponse(BaseModel):
    """What else goes to an order's supplier (issue #426)."""

    count: int | None = Field(
        description="Other orders to the supplier; null when the caller may not see the supplier"
    )
    more: bool = Field(description="More orders exist than were counted")
    total: Decimal | None = Field(
        description="Their approval values together, in the base currency; null when one of the"
        " values is hidden from the caller or missing"
    )
    currency: str = Field(description="The company's base currency")
    days: int = Field(description="How many days back orders are counted, by creation")


@router.get(
    "/orders/{order_id}/related",
    response_model=RelatedOrdersResponse,
    summary="Sum up the supplier's other recent orders",
    operation_id="purchasing_order_related",
    responses={
        403: {"description": "No read grant on orders"},
        404: {"description": "Unknown order in this tenant"},
    },
)
async def related_orders(
    order_id: UUID,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
) -> RelatedOrdersResponse:
    """Let an approver notice a purchase split into orders below the limit.

    Counted are the orders the caller may read that wait for approval or are
    approved: drafts, rejected and cancelled ones do not go to the supplier.
    By creation, not by the order date, which the buyer chooses.

    Reading the order is the permission check: whoever sees it through a
    share or an owner-only grant can be its approver too.
    """
    engine = _engine(ctx, tx, registries)
    order = await read_document(engine, ORDER, order_id)
    currency = await base_currency(engine, tx.connection, tenant_id=engine.tenant_id)
    supplier = order.get("supplier")
    if supplier is None:
        return RelatedOrdersResponse(
            count=None, more=False, total=None, currency=currency, days=RELATED_DAYS
        )
    since = datetime.now(UTC) - timedelta(days=RELATED_DAYS)
    filters = {
        "and": [
            {"field": "supplier", "op": "=", "value": str(supplier)},
            {"field": "id", "op": "!=", "value": str(order_id)},
            {"field": "docstatus", "op": "!=", "value": 2},
            {"field": "workflow_state", "op": "not_in", "value": NOT_SENT},
            {"field": "created_at", "op": ">=", "value": since.isoformat()},
        ]
    }
    page = await list_documents(
        engine, ORDER, filters=json.dumps(filters), fields="approval_cents", limit=RELATED_LIMIT
    )
    values = [item.get("approval_cents") for item in page["items"]]
    known = [value for value in values if value is not None]
    return RelatedOrdersResponse(
        count=len(values),
        more=page["next_cursor"] is not None,
        total=Decimal(sum(known)) / 100 if len(known) == len(values) else None,
        currency=currency,
        days=RELATED_DAYS,
    )
