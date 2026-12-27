"""Purchasing module: suppliers, purchase orders, purchase receipts.

``module`` is the ``erp.modules`` entry point (``ARCHITECTURE.md`` §9.3):
installing this package plus ``erp modules install purchasing`` makes the
module available to the API and the worker. The platform never imports
this package (``ARCHITECTURE.md`` §9.11); the API discovers it through
entry points and mounts its routers under ``/api/v1/m/purchasing`` (plus
the stable ``/api/v1/purchasing`` prefix from the manifest).
"""

from __future__ import annotations

from erp_core.modules.registration import Module, RegistrationContext, TenantContext

from erp_purchasing import api as purchasing_api
from erp_purchasing import hooks as purchasing_hooks
from erp_purchasing.api import ORDER, RECEIPT, router
from erp_purchasing.approval import SETTINGS
from erp_purchasing.fixtures import DEFAULT_FORMATS, ensure_default_formats
from erp_purchasing.invoice_sources import INVOICE_SOURCES_SERVICE, InvoiceSourcesService

__all__ = ["ORDER", "RECEIPT", "PurchasingModule", "module", "router"]


class PurchasingModule(Module):
    """First-party purchasing module: approval flow plus receipt posting."""

    name = "purchasing"

    def register(self, ctx: RegistrationContext) -> None:
        """Wire the totals/tracking hooks and the make-receipt route."""
        # Availability-only feature flag (ARCHITECTURE.md §9.12): the
        # manifest declares ``purchasing.orders``; merging here keeps
        # the provider visible to ``erp modules check`` and the shell.
        ctx.features.provide("purchasing.orders")
        # Feature + service behind one id: Invoicing reads orders and
        # receipts as invoice sources through it (issue #348).
        ctx.features.provide(INVOICE_SOURCES_SERVICE)
        ctx.services.provide(INVOICE_SOURCES_SERVICE, InvoiceSourcesService())
        # Printing asks for them when a tenant enables it after this module.
        ctx.services.provide("print_formats.purchasing", DEFAULT_FORMATS)
        ctx.hooks.register(
            purchasing_hooks.ORDER,
            "before_validate",
            purchasing_hooks.normalize_order_currency,
        )
        ctx.hooks.register(SETTINGS, "validate", purchasing_hooks.validate_purchasing_settings)
        ctx.hooks.register(SETTINGS, "after_update", purchasing_hooks.reroute_open_orders)
        ctx.hooks.register(
            purchasing_hooks.ORDER,
            "after_insert",
            purchasing_hooks.recompute_order_totals_after_insert,
        )
        ctx.hooks.register(
            purchasing_hooks.ORDER,
            "after_update",
            purchasing_hooks.recompute_order_totals_after_update,
        )
        ctx.hooks.register(
            purchasing_hooks.ORDER,
            "before_update",
            purchasing_hooks.guard_order_status_before_update,
        )
        ctx.hooks.register(
            purchasing_hooks.ORDER,
            "before_transition",
            purchasing_hooks.check_order_before_transition,
        )
        ctx.hooks.register(
            purchasing_hooks.ORDER,
            "before_submit",
            purchasing_hooks.validate_order_before_submit,
        )
        ctx.hooks.register(
            purchasing_hooks.ORDER, "on_submit", purchasing_hooks.submit_order_on_submit
        )
        ctx.hooks.register(
            purchasing_hooks.ORDER, "on_cancel", purchasing_hooks.cancel_order_on_cancel
        )
        ctx.hooks.register(
            purchasing_hooks.RECEIPT,
            "before_submit",
            purchasing_hooks.validate_receipt_before_submit,
        )
        ctx.hooks.register(
            purchasing_hooks.RECEIPT,
            "on_submit",
            purchasing_hooks.submit_receipt_on_submit,
        )
        ctx.hooks.register(
            purchasing_hooks.RECEIPT,
            "on_cancel",
            purchasing_hooks.reverse_receipt_on_cancel,
        )
        # Server-managed values an amendment must not carry over.
        ctx.hooks.register(
            purchasing_hooks.ORDER,
            "before_insert",
            purchasing_hooks.draft_order_status_before_insert,
        )
        ctx.hooks.register(
            purchasing_hooks.RECEIPT,
            "before_insert",
            purchasing_hooks.drop_receipt_stock_link_before_insert,
        )
        ctx.routers.add(purchasing_api.router)

    async def on_install(self, tenant_ctx: TenantContext) -> None:
        """Seed the default print formats on first enable (idempotent).

        Seeds no business data: enabling the module never creates
        suppliers or orders. Print formats insert only where the
        printing module is installed; enabling printing later does not
        retro-seed (the administrator copies the documented template).
        """
        await ensure_default_formats(tenant_ctx.connection, tenant_id=tenant_ctx.tenant_id)

    async def on_upgrade(self, tenant_ctx: TenantContext, from_version: str) -> None:
        """Insert print formats a newer version ships (existing rows kept)."""
        del from_version
        await ensure_default_formats(tenant_ctx.connection, tenant_id=tenant_ctx.tenant_id)


module = PurchasingModule()
