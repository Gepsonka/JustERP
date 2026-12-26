"""Purchasing module API routers (issue #49).

``router`` holds the module's custom endpoints; the API mounts it under
``/api/v1/m/purchasing`` plus the stable ``api_prefix``
(``/api/v1/purchasing``) with the router-level auth, tenant, rate-limit
and enablement guard, so the route below only declares its own grant
(``ARCHITECTURE.md`` §9.11, §10.6).

``POST /orders/{id}/make-receipt`` drafts a Purchase Receipt for the
not-yet-received quantities of an Approved order (partial receipts
allowed): the single write path creates the receipt, so grants,
validation, audit and the outbox behave exactly like the generic API.
What earlier drafts hold is not offered again, so simultaneous or repeated
requests do not draft the same goods twice (issue #456); with nothing left
the answer is a 409 that names those drafts. The quantities only move when
a receipt submits, and that check counts submitted receipts alone: goods
that arrived can always be received, whatever drafts lie around.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Annotated, Any
from uuid import UUID

from erp_core import errors
from erp_core.competing_drafts import competing_drafts
from erp_core.deps import RequestContext, TransactionContext
from erp_core.permissions import require_permission
from erp_core.sdk import (
    EngineHandle,
    EngineRegistries,
    create_document,
    ensure_document_right,
    get_engine_registries,
    read_document,
)
from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

from erp_purchasing.hooks import lock_order, remaining_for_order
from erp_purchasing.totals import to_decimal

ORDER = "purchasing.PurchaseOrder"
RECEIPT = "purchasing.PurchaseReceipt"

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


async def _drafted_per_line(
    connection: Any, *, tenant_id: UUID, order_id: UUID
) -> dict[str, dict[UUID, Decimal]]:
    """What draft receipts hold: quantity per receipt, by order line id."""
    rows = await connection.fetch(
        "SELECT l.purchase_order_line AS order_line, r.id AS receipt, SUM(l.qty) AS qty"
        " FROM purchasing.purchase_receipt_line l"
        " JOIN purchasing.purchase_receipt r ON r.id = l.parent_id AND r.tenant_id = l.tenant_id"
        " WHERE l.tenant_id = $1 AND r.purchase_order = $2 AND r.docstatus = 0"
        " AND l.deleted_at IS NULL AND r.deleted_at IS NULL"
        " GROUP BY l.purchase_order_line, r.id",
        tenant_id,
        order_id,
    )
    drafted: dict[str, dict[UUID, Decimal]] = {}
    for row in rows:
        drafted.setdefault(str(row["order_line"]), {})[row["receipt"]] = to_decimal(row["qty"])
    return drafted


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
    the submit hook enforces it authoritatively. The order is locked before
    it is read, so that simultaneous requests see each other's drafts.
    """
    engine = _engine(ctx, tx, registries)
    await lock_order(tx.connection, tenant_id=engine.tenant_id, order_id=order_id)
    order = await read_document(engine, ORDER, order_id)
    await ensure_document_right(engine, ORDER, "write", order)

    if int(order.get("docstatus", 0)) != 1 or order.get("workflow_state") != "Approved":
        raise errors.ValidationError(
            f"{ORDER} {order['name']} is not approved",
            field_errors=[{"field": "purchase_order", "message": "only approved orders receive"}],
        )

    stored = await remaining_for_order(tx.connection, tenant_id=engine.tenant_id, order_id=order_id)
    drafted = await _drafted_per_line(tx.connection, tenant_id=engine.tenant_id, order_id=order_id)
    open_lines: dict[UUID, dict[str, Any]] = {
        UUID(str(row["id"])): {
            "item": UUID(str(row["item"])),
            "rate": to_decimal(row["rate"] or 0),
            "remaining": max(
                to_decimal(row["remaining"]) - sum(drafted.get(str(row["id"]), {}).values()),
                Decimal(0),
            ),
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
                        **await competing_drafts(
                            engine, RECEIPT, drafted.get(str(requested.purchase_order_line), {})
                        ),
                    },
                )
            wanted.append(
                (requested.purchase_order_line, info["item"], requested.qty, info["rate"])
            )
    if not wanted:
        holding = {receipt for receipts in drafted.values() for receipt in receipts}
        conflict = errors.ConflictError(
            f"{ORDER} {order['name']} has nothing left to receive",
            code="purchasing.error.nothing_to_receive",
            params={
                "document": order["name"],
                **await competing_drafts(engine, RECEIPT, holding),
            },
        )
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
