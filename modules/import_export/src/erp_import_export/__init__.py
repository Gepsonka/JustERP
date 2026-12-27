"""CSV/XLSX import and export through the single write path (issues #52, #223).

The optional ``import_export`` module owns the whole bulk-transfer
feature: parsing, column mapping, limits, the ``import_export.transfer_job``
rows and the import/export API routes. The kernel keeps nothing — without
this module there is no transfer route, table, job, dependency or UI
(``ARCHITECTURE.md`` §9.11: strict absence).
"""

from __future__ import annotations

from erp_core.modules.registration import Module, RegistrationContext, TenantContext

__all__ = ["ImportExportModule", "module"]


class ImportExportModule(Module):
    """Optional bulk import/export module: registers routes and features."""

    name = "import_export"
    reinstall_on_enable = True

    def register(self, ctx: RegistrationContext) -> None:
        """Register the module's routes, jobs and services."""
        from erp_import_export import api as transfer_api
        from erp_import_export import jobs
        from erp_import_export.my_files import ExportFiles
        from erp_import_export.service import forget_files

        ctx.routers.add(transfer_api.router)
        ctx.jobs.load(jobs)
        ctx.files.provide(ExportFiles())
        ctx.features.provide("import.csv")
        ctx.features.provide("import.xlsx")
        ctx.features.provide("export.csv")
        ctx.features.provide("export.xlsx")
        # Compliance calls it when it anonymizes a person.
        ctx.features.provide("import_export.forget_files", forget_files)

    async def on_install(self, tenant_ctx: TenantContext) -> None:
        """Start without the files of an earlier time.

        An anonymization can't reach the files of a module that is switched off.
        """
        from erp_import_export.service import forget_files

        await forget_files(tenant_ctx.connection, tenant_id=tenant_ctx.tenant_id)


module = ImportExportModule()
