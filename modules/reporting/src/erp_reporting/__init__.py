"""Reporting module: no-code builder, query reports, dashboards (issue #53).

``module`` is the ``erp.modules`` entry point (``ARCHITECTURE.md`` §9.3):
installing this package plus ``erp modules install reporting`` makes the
module available to the API and the worker. The platform never imports
this package (``ARCHITECTURE.md`` §9.11); the API discovers it through
entry points, mounts its routers under ``/api/v1/m/reporting`` plus the
stable ``api_prefix`` (``/api/v1/reporting``), and the worker discovers
its ``reporting.export_requested`` job and the clean-up the same way.

The module provides ``reporting.builder``, ``reporting.query``,
``reporting.dashboards`` and ``reporting.export`` (availability: S3 file
storage configured, so finished exports have somewhere to go). It uses
``notifications.send`` and ``printing.render`` with ``fallback="skip"``
(``ARCHITECTURE.md`` §9.12): completion notices and PDF exports degrade
to a skip instead of failing when those modules are absent.
"""

from __future__ import annotations

from erp_core.modules.registration import Module, RegistrationContext, TenantContext
from erp_core.storage import s3_settings_from_env

__all__ = ["ReportingModule", "module"]


def _storage_configured(_tenant_id: str) -> bool:
    """Availability probe for ``reporting.export``: finished runs need S3."""
    settings = s3_settings_from_env()
    return bool(settings.endpoint_url and settings.bucket)


class ReportingModule(Module):
    """First-party reporting module: routes, export job, and features."""

    name = "reporting"
    reinstall_on_enable = True

    def register(self, ctx: RegistrationContext) -> None:
        """Mount the API router, expose the jobs, provide the features."""
        from erp_reporting import jobs as _jobs
        from erp_reporting.api import router
        from erp_reporting.my_files import ReportFiles
        from erp_reporting.service import DASHBOARD, check_widget_reports, forget_files

        ctx.routers.add(router)
        ctx.hooks.register(DASHBOARD, "validate", check_widget_reports)
        ctx.jobs.load(_jobs)
        ctx.files.provide(ReportFiles())
        ctx.features.provide("reporting.builder")
        ctx.features.provide("reporting.query")
        ctx.features.provide("reporting.dashboards")
        ctx.features.provide("reporting.export", check=_storage_configured)
        # Compliance calls it when it anonymizes a person.
        ctx.features.provide("reporting.forget_files", forget_files)

    async def on_install(self, tenant_ctx: TenantContext) -> None:
        """Start without the files of an earlier time.

        An anonymization can't reach the files of a module that is switched off.
        """
        from erp_reporting.service import forget_files

        await forget_files(tenant_ctx.connection, tenant_id=tenant_ctx.tenant_id)


module = ReportingModule()
