"""Printing module: Jinja document templates rendered to PDF in the worker.

``module`` is the ``erp.modules`` entry point (``ARCHITECTURE.md`` §9.3):
installing this package plus ``erp modules install printing`` makes the
module available to the API and the worker. The platform never imports
this package (``ARCHITECTURE.md`` §9.11); the API discovers it through
entry points, mounts its routers under ``/api/v1/m/printing``, and the
worker discovers its jobs the same way.

The module provides the ``printing.render`` feature (availability: S3
file storage configured, so finished PDFs have somewhere to go) and
seeds default formats for entities the tenant has (``on_install``).
"""

from __future__ import annotations

from erp_core.modules.registration import Module, RegistrationContext, TenantContext
from erp_core.storage import s3_settings_from_env

from erp_printing import jobs as _jobs
from erp_printing.api import router
from erp_printing.fixtures import FORMATS_SERVICE, PrintFormatsService, ensure_default_formats
from erp_printing.formats import PRINT_FORMAT_KEY, check_format_document
from erp_printing.my_files import PrintFiles
from erp_printing.prints import end_waiting, refuse_changes

PRINT_JOB_KEY = "printing.PrintJob"

__all__ = ["PRINT_JOB_KEY", "PrintingModule", "ensure_default_formats", "module"]


def _rendering_prerequisite(_tenant_id: str) -> bool | str:
    """Availability probe for ``printing.render``: S3 plus a working PDF backend.

    Finished PDFs need S3 (somewhere to put them) and a backend that can
    actually render: WeasyPrint with Pango in production, or the test
    double in development (``PRINTING_PDF_BACKEND=test-double``, which
    needs neither). Returns ``True`` when rendering can proceed, otherwise
    the precise reason (a Pango-less bare-metal host degrades with the
    backend's actionable message instead of queueing unrenderable jobs).
    """
    from erp_printing.pdf import PdfUnavailableError, get_pdf_renderer

    try:
        get_pdf_renderer()
    except PdfUnavailableError as exc:
        return str(exc)
    settings = s3_settings_from_env()
    if not (settings.endpoint_url and settings.bucket):
        return "file storage (S3) is not configured"
    return True


class PrintingModule(Module):
    """First-party printing module: routes, render job, and feature."""

    name = "printing"

    def register(self, ctx: RegistrationContext) -> None:
        """Mount the API router, expose the jobs, provide the feature."""
        ctx.routers.add(router)
        ctx.jobs.load(_jobs)
        ctx.files.provide(PrintFiles())
        ctx.hooks.register(PRINT_FORMAT_KEY, "validate", check_format_document)
        ctx.hooks.register(PRINT_JOB_KEY, "before_insert", refuse_changes)
        ctx.hooks.register(PRINT_JOB_KEY, "before_update", refuse_changes)
        ctx.hooks.register(PRINT_JOB_KEY, "before_delete", refuse_changes)
        ctx.features.provide("printing.render", check=_rendering_prerequisite)
        # Compliance calls it when it anonymizes a person.
        ctx.features.provide("printing.end_waiting", end_waiting)
        # Feature + service behind one id: Sales and Purchasing seed their
        # default formats through it instead of writing printing tables.
        ctx.features.provide(FORMATS_SERVICE)
        ctx.services.provide(FORMATS_SERVICE, PrintFormatsService())

    async def on_install(self, tenant_ctx: TenantContext) -> None:
        """Seed default formats for the tenant's entities (idempotent)."""
        await ensure_default_formats(tenant_ctx.connection, tenant_id=tenant_ctx.tenant_id)

    async def on_upgrade(self, tenant_ctx: TenantContext, from_version: str) -> None:
        """Insert defaults a newer version ships (existing rows untouched)."""
        await ensure_default_formats(tenant_ctx.connection, tenant_id=tenant_ctx.tenant_id)


module = PrintingModule()
