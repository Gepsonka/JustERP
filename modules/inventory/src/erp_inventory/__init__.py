"""Inventory module: items, warehouses, stock entries and the stock ledger.

``module`` is the ``erp.modules`` entry point (``ARCHITECTURE.md`` §9.3):
installing this package plus ``erp modules install inventory`` makes the
module available to the API and the worker. The platform never imports
this package (``ARCHITECTURE.md`` §9.11); the API discovers it through
entry points and mounts its routers under ``/api/v1/m/inventory`` (plus
the stable ``/api/v1/inventory`` prefix from the manifest).
"""

from __future__ import annotations

import logging

from erp_core.modules.registration import Module, RegistrationContext, TenantContext
from erp_core.naming import allocate_name
from erp_core.sdk import Table, insert

from erp_inventory import api as inventory_api
from erp_inventory import hooks as inventory_hooks
from erp_inventory import jobs as inventory_jobs
from erp_inventory.posting import STOCK_ENTRY, WAREHOUSE
from erp_inventory.service import ITEMS_SERVICE, STOCK_SERVICE, ItemsService, StockService

__all__ = ["InventoryModule", "module"]

logger = logging.getLogger(__name__)

WAREHOUSE_TABLE = Table(
    "inventory.warehouse", columns=("name", "warehouse_name", "owner_id", "version", "modified_at")
)


class InventoryModule(Module):
    """First-party inventory module: stock ledger, balances, reorder check."""

    name = "inventory"

    def register(self, ctx: RegistrationContext) -> None:
        """Wire services, hooks, routes and jobs (§9.12, §10.7, §13.3)."""
        # Feature + service behind one id: others gate on the feature and
        # call the service (``ARCHITECTURE.md`` §9.12, §10.7).
        ctx.features.provide(STOCK_SERVICE)
        ctx.features.provide(ITEMS_SERVICE)
        ctx.services.provide(STOCK_SERVICE, StockService())
        ctx.services.provide(ITEMS_SERVICE, ItemsService())
        ctx.hooks.register(
            STOCK_ENTRY, "before_submit", inventory_hooks.validate_stock_entry_before_submit
        )
        ctx.hooks.register(STOCK_ENTRY, "on_submit", inventory_hooks.post_stock_entry_on_submit)
        ctx.hooks.register(
            STOCK_ENTRY, "before_cancel", inventory_hooks.reverse_stock_entry_on_cancel
        )
        ctx.hooks.register(WAREHOUSE, "validate", inventory_hooks.validate_warehouse)
        ctx.routers.add(inventory_api.router)
        ctx.jobs.load(inventory_jobs)

    async def on_install(self, tenant_ctx: TenantContext) -> None:
        """Seed the default ``Main`` warehouse on first enable (idempotent).

        Runs once per tenant inside the enable transaction; re-enabling a
        disabled module keeps its data and does not run again. Existing
        ``Main`` rows (renamed or created by the tenant) are left alone.
        """
        tenant_id = tenant_ctx.tenant_id
        connection = tenant_ctx.connection
        existing = await connection.fetchval(
            "SELECT 1 FROM inventory.warehouse"
            " WHERE tenant_id = $1 AND warehouse_name = 'Main' AND deleted_at IS NULL",
            tenant_id,
        )
        if existing is not None:
            return
        name = await allocate_name(
            connection, tenant_id=tenant_id, series="WH-.#####", gap_free=True
        )
        await insert(
            connection,
            WAREHOUSE_TABLE,
            {"name": name, "warehouse_name": "Main", "owner_id": None},
            tenant_id=tenant_id,
        )
        logger.info("inventory on_install seeded Main warehouse for tenant %s", tenant_id)


module = InventoryModule()
