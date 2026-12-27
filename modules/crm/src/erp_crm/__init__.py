"""CRM module: customer master data and sales pipeline.

``module`` is the ``erp.modules`` entry point (``ARCHITECTURE.md`` §9.3):
installing this package plus ``erp modules install crm`` makes the module
available to the API and the worker. The platform never imports this
package (``ARCHITECTURE.md`` §9.11); the API discovers it through entry
points and mounts its routers under ``/api/v1/m/crm``.
"""

from __future__ import annotations

from erp_core.modules.registration import Module, RegistrationContext

from erp_crm.api import CustomerSummary, router
from erp_crm.conversion import CUSTOMER
from erp_crm.hooks import ADDRESS, validate_address
from erp_crm.service import CUSTOMERS_SERVICE, CustomersService

__all__ = ["CUSTOMER", "CrmModule", "CustomerSummary", "module", "router"]


class CrmModule(Module):
    """First-party CRM module: registers the CRM API routers."""

    name = "crm"

    def register(self, ctx: RegistrationContext) -> None:
        """Collect the CRM routers for mounting under ``/api/v1/m/crm``."""
        # Availability-only feature flag (ARCHITECTURE.md §9.12): the
        # manifest declares ``crm.lead_conversion``; merging here keeps
        # the provider visible to ``erp modules check`` and the shell.
        ctx.features.provide("crm.lead_conversion")
        # Feature + service behind one id: Sales reads customer names
        # through it instead of the customer table (issue #348).
        ctx.features.provide(CUSTOMERS_SERVICE)
        ctx.services.provide(CUSTOMERS_SERVICE, CustomersService())
        ctx.hooks.register(ADDRESS, "validate", validate_address)
        ctx.routers.add(router)


module = CrmModule()
