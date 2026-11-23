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

from erp_core.modules.registration import Module, RegistrationContext

from erp_invoicing import api as invoicing_api
from erp_invoicing import hooks as invoicing_hooks
from erp_invoicing.documents import INVOICE_SETTINGS, PURCHASE_INVOICE, SALES_INVOICE
from erp_invoicing.hooks import entity_hooks
from erp_invoicing.service import INVOICE_SERVICE, InvoiceService

__all__ = ["InvoicingModule", "module"]


class InvoicingModule(Module):
    """First-party invoicing module: invoices, tax and ledger posting."""

    name = "invoicing"

    def register(self, ctx: RegistrationContext) -> None:
        """Wire the availability flag, lifecycle hooks and conversion routes."""
        ctx.features.provide("invoicing.invoices")
        ctx.services.provide(INVOICE_SERVICE, InvoiceService())
        for entity in (SALES_INVOICE, PURCHASE_INVOICE):
            for event, hook in entity_hooks(entity).items():
                ctx.hooks.register(entity, event, hook)
        ctx.hooks.register(INVOICE_SETTINGS, "validate", invoicing_hooks.validate_settings)
        ctx.routers.add(invoicing_api.router)


module = InvoicingModule()
