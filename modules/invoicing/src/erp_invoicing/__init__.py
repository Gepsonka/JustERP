"""Invoicing module: sales and purchase invoices posting to the ledger.

``module`` is the ``erp.modules`` entry point (``ARCHITECTURE.md`` §9.3):
installing this package plus ``erp modules install invoicing`` makes the
module available to the API and the worker. The platform never imports
this package (§9.11); the API discovers it through entry points and
mounts its routers under ``/api/v1/m/invoicing`` (plus the stable
``/api/v1/invoicing`` prefix from the manifest).

Submitting an invoice posts a balanced voucher through the
``accounting.posting`` registry service and cancelling appends its
reversals; ``module.yaml`` declares ``accounting`` as a hard dependency
because an invoice is a ledger voucher. Sales and Purchasing stay
optional feature dependencies: without them the module still creates
and submits manual invoices, only the order/delivery conversions are
unavailable (§9.12).
"""

from __future__ import annotations

from erp_core.modules.registration import Module, RegistrationContext, TenantContext
from erp_core.services import get_service_registry

from erp_invoicing import api as invoicing_api
from erp_invoicing import hooks as invoicing_hooks
from erp_invoicing import ledger_currency
from erp_invoicing.fixtures import DEFAULT_FORMATS, ensure_default_formats
from erp_invoicing.hooks import entity_hooks
from erp_invoicing.kinds import INVOICE_SETTINGS, PURCHASE_INVOICE, SALES_INVOICE
from erp_invoicing.personal import PERSONAL_COPIES_SERVICE, InvoiceCopies
from erp_invoicing.service import INVOICE_SERVICE, InvoiceService

__all__ = ["InvoicingModule", "module"]


class InvoicingModule(Module):
    """First-party invoicing module: invoices, tax and ledger posting."""

    name = "invoicing"
    #: ``on_install`` is idempotent, and the ledger may have gained entries
    #: while the module was switched off.
    reinstall_on_enable = True

    def register(self, ctx: RegistrationContext) -> None:
        """Wire the availability flag, lifecycle hooks and conversion routes."""
        ctx.features.provide("invoicing.invoices")
        ctx.services.provide(INVOICE_SERVICE, InvoiceService())
        # Printing asks for them when a tenant enables it after this module.
        ctx.services.provide("print_formats.invoicing", DEFAULT_FORMATS)
        ctx.services.provide(PERSONAL_COPIES_SERVICE, InvoiceCopies())
        for entity in (SALES_INVOICE, PURCHASE_INVOICE):
            for event, hook in entity_hooks(entity).items():
                ctx.hooks.register(entity, event, hook)
        ctx.hooks.register(INVOICE_SETTINGS, "validate", invoicing_hooks.validate_settings)
        # Before accounting posts, so two first postings lock in one order.
        ctx.hooks.register(
            "accounting.JournalEntry", "before_submit", invoicing_hooks.book_for_journal_entry
        )
        ledger_currency.register_write_hooks()
        ctx.routers.add(invoicing_api.router)

    async def on_install(self, tenant_ctx: TenantContext) -> None:
        """Ship the print formats; fix a chosen base currency of a used ledger (#443)."""
        connection, tenant_id = tenant_ctx.connection, tenant_ctx.tenant_id
        await ensure_default_formats(connection, tenant_id=tenant_id)
        services = get_service_registry()
        ledger = services.optional("accounting.posting")
        if ledger is None or not await ledger.has_entries(connection, tenant_id=tenant_id):
            return
        await ledger_currency.book_base_currency(
            connection,
            tenant_id=tenant_id,
            services=services,
            features=await ledger_currency.stored_features(connection, tenant_id=tenant_id),
            only_chosen=True,
        )

    async def on_upgrade(self, tenant_ctx: TenantContext, from_version: str) -> None:
        """Insert print formats a newer version ships (existing rows untouched)."""
        del from_version
        await ensure_default_formats(tenant_ctx.connection, tenant_id=tenant_ctx.tenant_id)


module = InvoicingModule()
