"""Sales module API routes: the quote-to-delivery flow actions (issue #48).

``router`` holds the module's custom endpoints; the API mounts it under
``/api/v1/m/sales`` plus the stable ``api_prefix`` (``/api/v1/sales``)
with the router-level auth, tenant, rate-limit and enablement guard, so
the routes below only declare their own grants (``ARCHITECTURE.md``
§9.11, §10.6).

Endpoints:

- ``POST /quotations/{id}/make-order``: convert an Accepted quotation
  to a Sales Order (idempotent: a second call is a 409 pointing at the
  existing order).
- ``POST /orders/{id}/make-delivery``: create a Delivery Note draft for
  the order's undelivered quantities (partial deliveries allowed;
  over-delivery refused; a fully delivered order is a 409).

Both run through the single write path — every write goes through the
generic engine services (``create_document``), so grants, validation,
audit and the outbox behave exactly like the generic API. The flow
gates mirror the CRM lead conversion: the route requires the ``read``
grant on the source, and the caller's ``write`` grant is judged against
the loaded source document, so a Sales User with an owner-only write
grant converts and delivers only their own documents (403 otherwise).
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
from erp_core.sdk.http import repeat_safe
from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from erp_sales.documents import (
    DELIVERY_NOTE,
    QUOTATION,
    SALES_ORDER,
    delivered_per_order_line,
    drafts_delivering,
    lock_order_lines,
    over_delivered,
    undelivered_lines,
)

__all__ = ["router"]

#: Entity keys read and written by the flow actions.
QUOTATION_KEY = QUOTATION
ORDER_KEY = SALES_ORDER
DELIVERY_KEY = DELIVERY_NOTE
WAREHOUSE_KEY = "inventory.Warehouse"

RegistriesContext = Annotated[EngineRegistries, Depends(get_engine_registries)]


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


async def _existing_order_for_quotation(
    engine: EngineHandle, quotation_id: UUID
) -> dict[str, Any] | None:
    """The live order made from ``quotation_id``, if any (idempotency probe)."""
    row = await engine.tx.connection.fetchrow(
        "SELECT id, name FROM sales.sales_order"
        " WHERE tenant_id = $1 AND source_quotation = $2 AND deleted_at IS NULL"
        " ORDER BY created_at ASC LIMIT 1",
        engine.tenant_id,
        quotation_id,
    )
    return dict(row) if row is not None else None


class MakeOrderRequest(BaseModel):
    """Options for ``POST /quotations/{id}/make-order``."""

    model_config = ConfigDict(extra="forbid")

    order_date: date | None = Field(default=None, description="Order date (defaults to today)")
    delivery_date: date | None = Field(
        default=None, description="Promised delivery date (must not precede the order date)"
    )
    notes: str | None = Field(default=None, description="Notes copied onto the order")


class DeliveryLineRequest(BaseModel):
    """One requested shipment: an order line plus a partial quantity."""

    model_config = ConfigDict(extra="forbid")

    sales_order_line: UUID = Field(description="Sales order line to deliver")
    qty: Decimal = Field(description="Quantity to ship (must not exceed the undelivered rest)")


class MakeDeliveryRequest(BaseModel):
    """Options for ``POST /orders/{id}/make-delivery``."""

    model_config = ConfigDict(extra="forbid")

    warehouse: UUID = Field(description="Warehouse the shipment leaves from")
    posting_date: date | None = Field(default=None, description="Posting date (defaults to today)")
    lines: list[DeliveryLineRequest] | None = Field(
        default=None,
        description="Partial shipment (defaults to every undelivered quantity)",
    )
    notes: str | None = Field(default=None, description="Notes copied onto the delivery note")


#: The flow actions answer with the created document, exactly like the
#: generic resource routes (``JSONResponse`` over the serialized engine
#: document: UUIDs, dates and Decimals already render as strings).
router = APIRouter()


@router.post(
    "/quotations/{quotation_id}/make-order",
    status_code=201,
    summary="Convert an accepted quotation to a sales order",
    operation_id="sales_quotation_make_order",
    responses={
        400: {"description": "Quotation is not accepted, or the dates do not order"},
        403: {"description": "No read grant on quotations, or no write grant on this quotation"},
        404: {"description": "Unknown quotation in this tenant"},
        409: {"description": "Quotation already converted to a sales order"},
    },
)
@repeat_safe
async def make_order(
    quotation_id: UUID,
    body: MakeOrderRequest,
    ctx: Annotated[RequestContext, Depends(require_permission(QUOTATION_KEY, "read"))],
    tx: TransactionContext,
    registries: RegistriesContext,
) -> JSONResponse:
    """Create a Sales Order from an Accepted quotation (idempotent, audited).

    Copies customer, currency and lines (resolved rates included); the
    order starts as a Draft with server-computed totals. A reconversion
    is refused with a 409 pointing at the existing order.
    """
    engine = _engine(ctx, tx, registries)
    quotation = await read_document(engine, QUOTATION_KEY, quotation_id)
    await ensure_document_right(engine, QUOTATION_KEY, "write", quotation)

    if quotation.get("status") != "Accepted":
        raise errors.ValidationError(
            f"{QUOTATION_KEY} {quotation['name']} is not accepted",
            field_errors=[
                {
                    "field": "status",
                    "message": "only accepted quotations convert to sales orders",
                }
            ],
        )
    existing = await _existing_order_for_quotation(engine, quotation_id)
    if existing is not None:
        conflict = errors.ConflictError(
            f"{QUOTATION_KEY} {quotation['name']} is already converted"
            f" to sales order {existing['name']}"
        )
        conflict.details["sales_order"] = {"id": str(existing["id"])}
        raise conflict

    quote_lines = quotation.get("lines") or []
    if not quote_lines:
        raise errors.ValidationError(
            f"{QUOTATION_KEY} {quotation['name']} has no lines to convert",
            field_errors=[{"field": "lines", "message": "at least one line is required"}],
        )
    order = await create_document(
        engine,
        ORDER_KEY,
        {
            "customer": quotation["customer"],
            "source_quotation": str(quotation_id),
            "order_date": (body.order_date or date.today()).isoformat(),
            **(
                {"delivery_date": body.delivery_date.isoformat()}
                if body.delivery_date is not None
                else {}
            ),
            "currency_code": quotation.get("currency_code") or "USD",
            **({"notes": body.notes} if body.notes is not None else {}),
            "lines": [
                {
                    "item": line["item"],
                    "qty": line["qty"],
                    "rate": line["rate"],
                    "discount_percent": line.get("discount_percent", 0),
                    "tax_rate": line.get("tax_rate", 0),
                }
                for line in quote_lines
            ],
        },
    )
    return JSONResponse(status_code=201, content=order)


async def _read_order(engine: EngineHandle, order_id: UUID) -> dict[str, Any]:
    """The order, submitted and one the caller may write; refused otherwise."""
    order = await read_document(engine, ORDER_KEY, order_id)
    await ensure_document_right(engine, ORDER_KEY, "write", order)
    if int(order.get("docstatus", 0)) != 1:
        raise errors.ValidationError(
            f"{ORDER_KEY} {order['name']} is not submitted",
            field_errors=[
                {"field": "docstatus", "message": "submit the sales order before delivering"}
            ],
        )
    return order


@router.post(
    "/orders/{order_id}/make-delivery",
    status_code=201,
    summary="Create a delivery note for the undelivered quantities",
    operation_id="sales_order_make_delivery",
    responses={
        400: {"description": "Order not submitted, bad warehouse, or over-delivery"},
        403: {"description": "No read grant on orders, or no write grant on this order"},
        404: {"description": "Unknown order (or warehouse) in this tenant"},
        409: {"description": "Order is fully delivered"},
    },
)
@repeat_safe
async def make_delivery(
    order_id: UUID,
    body: MakeDeliveryRequest,
    ctx: Annotated[RequestContext, Depends(require_permission(ORDER_KEY, "read"))],
    tx: TransactionContext,
    registries: RegistriesContext,
) -> JSONResponse:
    """Create a Delivery Note draft for what the order still owes.

    Defaults to every undelivered quantity; ``lines`` ships a partial
    selection instead. The draft submits through the generic lifecycle,
    which posts the stock. A fully delivered order is refused with a 409.
    """
    engine = _engine(ctx, tx, registries)
    connection = engine.tx.connection
    # Only an order this caller can deliver is locked. A draft counts as
    # delivered here, so simultaneous requests must see each other's: whatever
    # is read after the lock includes them (issue #456).
    await _read_order(engine, order_id)
    await lock_order_lines(connection, engine.tenant_id, order_id)
    order = await _read_order(engine, order_id)
    # The warehouse loads through the generic read: another tenant's
    # warehouse reads as 404, like every other lookup.
    await read_document(engine, WAREHOUSE_KEY, body.warehouse)

    order_lines = {UUID(str(line["id"])): line for line in (order.get("lines") or [])}
    if not order_lines:
        raise errors.ValidationError(
            f"{ORDER_KEY} {order['name']} has no lines to deliver",
            field_errors=[{"field": "lines", "message": "at least one line is required"}],
        )
    allocated = await delivered_per_order_line(connection, engine.tenant_id, order_id)
    if body.lines is not None:
        wanted: dict[UUID, Decimal] = {}
        for requested in body.lines:
            if requested.sales_order_line not in order_lines:
                raise errors.ValidationError(
                    "Invalid delivery request: a line is not on this sales order",
                    field_errors=[
                        {
                            "field": "lines",
                            "message": f"{requested.sales_order_line} is not a line of this order",
                        }
                    ],
                )
            try:
                qty = (
                    requested.qty
                    if isinstance(requested.qty, Decimal)
                    else Decimal(str(requested.qty))
                )
            except Exception as exc:
                raise errors.ValidationError(
                    "Invalid delivery request: a quantity is not numeric",
                    field_errors=[{"field": "lines", "message": "qty must be numeric"}],
                ) from exc
            if qty <= 0:
                raise errors.ValidationError(
                    "Invalid delivery request: quantities must be positive",
                    field_errors=[{"field": "lines", "message": "qty must be positive"}],
                )
            wanted[requested.sales_order_line] = (
                wanted.get(requested.sales_order_line, Decimal(0)) + qty
            )
        shipment: list[dict[str, Any]] = []
        for line_id, qty in wanted.items():
            source = order_lines[line_id]
            left = Decimal(str(source["qty"])) - allocated.get(line_id, Decimal(0))
            if qty > left:
                raise await over_delivered(
                    engine,
                    order_id,
                    line_id,
                    message=f"Invalid delivery request: {qty} exceeds the undelivered {left}",
                    field="lines",
                    left=left,
                )
            shipment.append(
                {
                    "item": source["item"],
                    "qty": str(qty),
                    "rate": source.get("rate"),
                    "discount_percent": source.get("discount_percent") or 0,
                    "tax_rate": source.get("tax_rate") or 0,
                    "sales_order_line": str(line_id),
                }
            )
        if not shipment:
            raise errors.ValidationError(
                "Invalid delivery request: no lines to deliver",
                field_errors=[{"field": "lines", "message": "at least one line is required"}],
            )
    else:
        remaining = await undelivered_lines(connection, engine.tenant_id, order_id)
        if not remaining:
            drafts = await drafts_delivering(connection, engine.tenant_id, order_id)
            conflict = errors.ConflictError(
                f"{ORDER_KEY} {order['name']} has nothing left to deliver",
                code="sales.error.nothing_to_deliver",
                params={
                    "document": order["name"],
                    **await competing_drafts(engine, DELIVERY_KEY, drafts),
                },
            )
            conflict.details["sales_order"] = {"id": str(order_id)}
            raise conflict
        shipment = [
            {
                "item": str(entry["item"]),
                "qty": str(entry["qty"]),
                "rate": entry["rate"],
                "discount_percent": entry["discount_percent"] or 0,
                "tax_rate": entry["tax_rate"] or 0,
                "sales_order_line": str(entry["order_line"]),
            }
            for entry in remaining
        ]

    note = await create_document(
        engine,
        DELIVERY_KEY,
        {
            "customer": order["customer"],
            "sales_order": str(order_id),
            "posting_date": (body.posting_date or date.today()).isoformat(),
            "warehouse": str(body.warehouse),
            "currency_code": order.get("currency_code") or "USD",
            **({"notes": body.notes} if body.notes is not None else {}),
            "lines": shipment,
        },
    )
    return JSONResponse(status_code=201, content=note)
