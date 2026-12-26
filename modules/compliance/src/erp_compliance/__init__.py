"""Compliance module: tenant export and personal data anonymization.

``module`` is the ``erp.modules`` entry point (ARCHITECTURE.md section 9.3):
installing this package plus ``erp modules install compliance`` makes the
module available to the API and the worker. The platform never imports
this package (section 9.11); the API discovers it through entry points,
mounts its routers under ``/api/v1/m/compliance`` (plus the stable
``/api/v1/compliance`` prefix), and the worker discovers the
``compliance.purge_expired`` schedule the same way.

The module provides the ``compliance.export`` and
``compliance.anonymization`` features and degrades through
``config.export`` with ``fallback="skip"``: tenant customizations join
the full export as config-as-code when config_as_code is enabled, and
are otherwise left out (section 9.12). Anonymization ends the prints that
still wait through ``printing.end_waiting`` in the same way.
"""

from __future__ import annotations

from erp_core.modules.registration import Module, RegistrationContext

__all__ = ["ComplianceModule", "module"]


class ComplianceModule(Module):
    """Optional compliance module: routes, jobs and features."""

    name = "compliance"

    def register(self, ctx: RegistrationContext) -> None:
        """Register the module's routes, jobs and services."""
        from erp_compliance import api as compliance_api
        from erp_compliance import jobs as compliance_jobs

        ctx.routers.add(compliance_api.router)
        ctx.jobs.load(compliance_jobs)
        ctx.features.provide("compliance.export")
        ctx.features.provide("compliance.anonymization")


module = ComplianceModule()
