"""Sales module: quotations, sales orders, deliveries and item prices.

``module`` is the ``erp.modules`` entry point (``ARCHITECTURE.md`` §9.3):
installing this package plus ``erp modules install sales`` makes the
module available to the API and the worker. The platform never imports
this package (``ARCHITECTURE.md`` §9.11); the API discovers it through
entry points and mounts its routers under ``/api/v1/m/sales`` (plus the
stable ``/api/v1/sales`` prefix from the manifest).
"""

from __future__ import annotations

import logging

from erp_core.modules.registration import Module, RegistrationContext, TenantContext

from erp_sales import api as sales_api
from erp_sales import hooks as sales_hooks
from erp_sales.api import router
from erp_sales.controllers import (
    DeliveryNoteController,
    QuotationController,
    SalesOrderController,
)
from erp_sales.documents import DELIVERY_NOTE, QUOTATION, SALES_ORDER
from erp_sales.fixtures import DEFAULT_FORMATS, ensure_default_sales_formats
from erp_sales.invoice_sources import INVOICE_SOURCES_SERVICE, InvoiceSourcesService
from erp_sales.pricing import PRICING_SERVICE, DefaultPricingService

__all__ = [
    "PRICING_SERVICE",
    "SalesModule",
    "ensure_default_sales_formats",
    "module",
    "router",
]

logger = logging.getLogger(__name__)


class SalesModule(Module):
    """First-party sales module: quote-to-delivery flow and pricing service."""

    name = "sales"

    def register(self, ctx: RegistrationContext) -> None:
        """Wire services, controllers, hooks and routes (§9.12, §10.3, §10.4, §10.6, §10.7)."""
        # Feature + service behind one id: others gate on the feature and
        # call the service (``ARCHITECTURE.md`` §9.12, §10.7).
        ctx.features.provide("sales.pricing")
        ctx.services.provide(PRICING_SERVICE, DefaultPricingService())
        ctx.features.provide(INVOICE_SOURCES_SERVICE)
        ctx.services.provide(INVOICE_SOURCES_SERVICE, InvoiceSourcesService())
        # Printing asks for them when a tenant enables it after this module.
        ctx.services.provide("print_formats.sales", DEFAULT_FORMATS)
        # Owner controllers for the three priced documents (§10.4): the
        # write hooks below call ``compute_totals`` once the lines are
        # stored, because ``validate`` only ever sees parent columns.
        ctx.controllers.register_owner(QUOTATION, QuotationController)
        ctx.controllers.register_owner(SALES_ORDER, SalesOrderController)
        ctx.controllers.register_owner(DELIVERY_NOTE, DeliveryNoteController)
        # Server-managed fields stay visible (writable metadata, so
        # reads, lists and prints see them) but only hooks move them:
        # the guards reset them on insert and refuse client edits.
        ctx.hooks.register(SALES_ORDER, "before_insert", sales_hooks.guard_order_status_on_insert)
        ctx.hooks.register(SALES_ORDER, "before_update", sales_hooks.guard_order_status_on_update)
        ctx.hooks.register(
            DELIVERY_NOTE, "before_insert", sales_hooks.guard_delivery_link_on_insert
        )
        ctx.hooks.register(
            DELIVERY_NOTE, "before_insert", sales_hooks.lock_delivered_lines_on_insert
        )
        ctx.hooks.register(
            DELIVERY_NOTE, "before_update", sales_hooks.guard_delivery_link_on_update
        )
        # Server-side totals after every create and update.
        for entity in (QUOTATION, SALES_ORDER, DELIVERY_NOTE):
            ctx.hooks.register(entity, "after_insert", sales_hooks.recalculate(entity))
            ctx.hooks.register(entity, "after_update", sales_hooks.recalculate(entity))
        # Order status follows the lifecycle.
        ctx.hooks.register(SALES_ORDER, "on_submit", sales_hooks.mark_order_to_deliver_on_submit)
        ctx.hooks.register(SALES_ORDER, "before_cancel", sales_hooks.mark_order_cancelled_on_cancel)
        # Deliveries guard quantities, then post (and reverse) stock.
        ctx.hooks.register(
            DELIVERY_NOTE, "before_submit", sales_hooks.refuse_empty_delivery_before_submit
        )
        ctx.hooks.register(DELIVERY_NOTE, "on_submit", sales_hooks.post_delivery_on_submit)
        ctx.hooks.register(
            DELIVERY_NOTE, "before_cancel", sales_hooks.reverse_delivery_before_cancel
        )
        ctx.routers.add(sales_api.router)

    async def on_install(self, tenant_ctx: TenantContext) -> None:
        """Seed default print formats where printing is enabled (idempotent).

        Runs once per tenant on first enable; re-enabling keeps tenant
        data and does not run again. Tenants without printing get no
        formats (the ``printing.formats`` feature dependency skips).
        """
        inserted = await ensure_default_sales_formats(
            tenant_ctx.connection, tenant_id=tenant_ctx.tenant_id
        )
        if inserted:
            logger.info(
                "sales on_install seeded print formats for tenant %s: %s",
                tenant_ctx.tenant_id,
                sorted(inserted),
            )

    async def on_upgrade(self, tenant_ctx: TenantContext, from_version: str) -> None:
        """Insert print formats a newer version ships (existing rows untouched)."""
        del from_version
        await ensure_default_sales_formats(tenant_ctx.connection, tenant_id=tenant_ctx.tenant_id)


module = SalesModule()
