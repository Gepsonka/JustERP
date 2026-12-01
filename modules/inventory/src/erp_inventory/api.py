"""Inventory API routes: the stock balance endpoint (issue #50).

``router`` holds the module's custom endpoints; the API mounts it under
``/api/v1/m/inventory`` plus the stable ``api_prefix``
(``/api/v1/inventory``) with the router-level auth, tenant, rate-limit
and enablement guard, so the route below only declares its own grant
(``ARCHITECTURE.md`` §9.11, §10.6).

``GET /stock`` answers from the Bin cache through the ``inventory.stock``
service — other modules call the same service, so the route and the
consumers can never disagree about a balance.
"""

from __future__ import annotations

from typing import Annotated, cast
from uuid import UUID

from erp_api.registries import EngineRegistries, get_engine_registries
from erp_api.resource.compiled import EngineHandle
from erp_api.resource.read import read_document
from erp_core.deps import CurrentContext, TransactionContext
from erp_core.permissions import require_permission
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from erp_inventory import service as stock_service
from erp_inventory.posting import ITEM, WAREHOUSE
from erp_inventory.service import STOCK_SERVICE, StockService

#: Module router with paths relative to the mount point (``ARCHITECTURE.md``
#: §10.6): authentication, tenant scoping, rate limits and the per-tenant
#: enablement guard come from the mount itself, so routes only declare
#: their permission grants.
router = APIRouter()

RegistriesContext = Annotated[EngineRegistries, Depends(get_engine_registries)]

ReadGrant = Annotated[CurrentContext, Depends(require_permission("inventory.Bin", "read"))]

BIN_ENTITY = "inventory.Bin"


class WarehouseBalance(BaseModel):
    """One Bin row: the quantity of an item in one warehouse."""

    model_config = {"extra": "ignore"}

    warehouse: str = Field(description="Warehouse id")
    qty: str = Field(description="On-hand quantity (decimal as string)")


class StockBalanceResponse(BaseModel):
    """Balances for one item, tenant-scoped through the Bin cache."""

    model_config = {"extra": "ignore"}

    item: str = Field(description="Item id")
    warehouse: str | None = Field(default=None, description="Warehouse id when the query names one")
    qty: str = Field(description="On-hand quantity (decimal as string)")
    balances: list[WarehouseBalance] = Field(
        default_factory=list,
        description="Per-warehouse breakdown (only when no warehouse is named)",
    )


def _engine(
    ctx: CurrentContext, tx: TransactionContext, registries: EngineRegistries
) -> EngineHandle:
    """Engine handle for module routes (same shape as the generic routes)."""
    return EngineHandle(
        tx=tx,
        registries=registries,
        tenant_id=UUID(ctx.tenant_id),
        user_id=UUID(ctx.user_id),
        roles=tuple(ctx.roles),
    )


async def _service(registries: EngineRegistries) -> StockService:
    """The ``inventory.stock`` service, resolved through the registry.

    The module provides it at startup; resolving (instead of importing a
    singleton) keeps the route on the same instance every other module
    sees through ``ctx.services.optional``.
    """
    provided = registries.services.optional(STOCK_SERVICE)
    if provided is None:  # pragma: no cover - wiring is verified at startup
        return StockService()
    return cast("StockService", provided)


@router.get(
    "/stock",
    response_model=StockBalanceResponse,
    summary="Stock balances for one item",
    operation_id="inventory_stock_balance",
    responses={
        400: {"description": "Missing or invalid item id"},
        403: {"description": "No read grant on stock balances"},
        404: {"description": "Unknown item (or warehouse) in this tenant"},
    },
)
async def stock_balance(
    ctx: ReadGrant,
    tx: TransactionContext,
    registries: RegistriesContext,
    item: Annotated[UUID, Query(description="Item id")],
    warehouse: Annotated[UUID | None, Query(description="Warehouse id")] = None,
) -> StockBalanceResponse:
    """Return Bin balances for one item (tenant-scoped Bin reads).

    The item — and the warehouse when named — load through the generic
    read, so another tenant's masters read as 404 exactly like every
    other lookup, while the quantities come from the ``inventory.stock``
    service over the Bin cache.
    """
    engine = _engine(ctx, tx, registries)
    await read_document(engine, ITEM, item)
    if warehouse is not None:
        await read_document(engine, WAREHOUSE, warehouse)
    svc = await _service(registries)
    if warehouse is not None:
        qty = await svc.get_balance(tx.connection, UUID(ctx.tenant_id), item, warehouse)
        return StockBalanceResponse(item=str(item), warehouse=str(warehouse), qty=str(qty))
    total = await svc.get_balance(tx.connection, UUID(ctx.tenant_id), item)
    rows = await stock_service.list_balances(
        tx.connection, tenant_id=UUID(ctx.tenant_id), item_id=item
    )
    return StockBalanceResponse(
        item=str(item),
        warehouse=None,
        qty=str(total),
        balances=[
            WarehouseBalance(warehouse=str(row["warehouse"]), qty=str(row["qty"])) for row in rows
        ],
    )
