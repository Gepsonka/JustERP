"""CSV/XLSX import and export through the single write path (issues #52, #223).

The optional ``import_export`` module owns the whole bulk-transfer
feature: parsing, column mapping, limits, the ``import_export.transfer_job``
rows and the import/export API routes. The kernel keeps nothing — without
this module there is no transfer route, table, job, dependency or UI
(``ARCHITECTURE.md`` §9.11: strict absence).
"""

from __future__ import annotations

from erp_core.modules.registration import Module, RegistrationContext

__all__ = ["ImportExportModule", "module"]


class ImportExportModule(Module):
    """Optional bulk import/export module: registers routes and features."""

    name = "import_export"

    def register(self, ctx: RegistrationContext) -> None:
        """Register the module's routes, jobs and services."""
        from erp_import_export import api as transfer_api

        ctx.routers.add(transfer_api.router)
        ctx.features.provide("import.csv")
        ctx.features.provide("import.xlsx")
        ctx.features.provide("export.csv")
        ctx.features.provide("export.xlsx")


module = ImportExportModule()
