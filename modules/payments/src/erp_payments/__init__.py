"""Payments module: payment entries, invoice allocation and bank reconciliation.

``module`` is the ``erp.modules`` entry point (``ARCHITECTURE.md`` §9.3):
installing this package plus ``erp modules install payments`` makes the
module available to the API and the worker. The platform never imports
this package (§9.11); the API discovers it through entry points and
mounts its router under ``/api/v1/m/payments`` (plus the stable
``/api/v1/payments`` prefix from the manifest).

Payments are ledger vouchers, so ``accounting`` is a hard dependency;
they settle invoices, so ``invoicing`` is one too. The module reaches
both through registry services (``accounting.posting`` and
``invoicing.invoices``) and never imports their Python packages.
"""

from __future__ import annotations

from erp_core.modules.registration import Module, RegistrationContext, TenantContext

from erp_payments import api as payments_api
from erp_payments import guards as payments_guards
from erp_payments import hooks as payments_hooks
from erp_payments.documents import (
    BANK_ACCOUNT,
    BANK_STATEMENT,
    BANK_STATEMENT_LINE,
    PAYMENT_ENTRY,
    PAYMENT_SETTINGS,
)
from erp_payments.fixtures import DEFAULT_FORMATS, ensure_default_formats
from erp_payments.service import INVOICE_ACCOUNTS_SERVICE, InvoiceAccountsService

__all__ = ["PaymentsModule", "module"]


class PaymentsModule(Module):
    """First-party payments module: entries, matching and reconciliation."""

    name = "payments"

    def register(self, ctx: RegistrationContext) -> None:
        """Wire the availability flags, lifecycle hooks and routes (§9.12, §10.3)."""
        ctx.features.provide("payments.entries")
        ctx.features.provide("payments.reconciliation")
        ctx.features.provide(INVOICE_ACCOUNTS_SERVICE)
        ctx.services.provide(INVOICE_ACCOUNTS_SERVICE, InvoiceAccountsService())
        # Printing asks for them when a tenant enables it after this module.
        ctx.services.provide("print_formats.payments", DEFAULT_FORMATS)
        # Table guards (issue #359): payments-owned after-write hooks.
        payments_guards.register_write_hooks()
        for event, hook in payments_hooks.payment_entry_hooks().items():
            ctx.hooks.register(PAYMENT_ENTRY, event, hook)
        ctx.hooks.register(PAYMENT_SETTINGS, "validate", payments_hooks.validate_payment_settings)
        for event, hook in payments_hooks.bank_account_hooks().items():
            ctx.hooks.register(BANK_ACCOUNT, event, hook)
        for event, hook in payments_hooks.bank_statement_hooks().items():
            ctx.hooks.register(BANK_STATEMENT, event, hook)
        for event, hook in payments_hooks.bank_statement_line_hooks().items():
            ctx.hooks.register(BANK_STATEMENT_LINE, event, hook)
        ctx.routers.add(payments_api.router)

    async def on_install(self, tenant_ctx: TenantContext) -> None:
        """Ship the print formats (idempotent); without printing there are none."""
        await ensure_default_formats(tenant_ctx.connection, tenant_id=tenant_ctx.tenant_id)

    async def on_upgrade(self, tenant_ctx: TenantContext, from_version: str) -> None:
        """Insert print formats a newer version ships (existing rows untouched)."""
        del from_version
        await ensure_default_formats(tenant_ctx.connection, tenant_id=tenant_ctx.tenant_id)


module = PaymentsModule()
