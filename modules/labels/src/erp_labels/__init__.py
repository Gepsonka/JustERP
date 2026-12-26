"""Labels module: label stock, templates, and label prints as PDF or ZPL.

``module`` is the ``erp.modules`` entry point (``ARCHITECTURE.md`` §9.3).
The module works for every entity and depends on none: other modules ship
label templates as data in ``metadata/labels/*.yaml``, and the web client
offers "Print labels" on every document and list that has a template.

It provides the ``labels.print`` feature: finished files need the S3 store.
Designing templates and previewing them works without it.
"""

from __future__ import annotations

from erp_core.modules.registration import Module, RegistrationContext, TenantContext
from erp_core.storage import s3_settings_from_env

from erp_labels import jobs
from erp_labels.api import router
from erp_labels.store import (
    LABEL_STOCK,
    LABEL_TEMPLATE,
    check_stock_document,
    check_template_document,
    seed_stock,
)

__all__ = ["LabelsModule", "module"]


def _storage_ready(_tenant_id: str) -> bool | str:
    settings = s3_settings_from_env()
    if not settings.endpoint_url or not settings.bucket:
        return "file storage (S3) is not configured"
    return True


class LabelsModule(Module):
    """First-party label printing module."""

    name = "labels"

    def register(self, ctx: RegistrationContext) -> None:
        """Mount the API, expose the print job, check stock and templates on write."""
        ctx.routers.add(router)
        ctx.jobs.load(jobs)
        ctx.features.provide("labels.print", check=_storage_ready)
        ctx.hooks.register(LABEL_STOCK, "validate", check_stock_document)
        ctx.hooks.register(LABEL_TEMPLATE, "validate", check_template_document)

    async def on_install(self, tenant_ctx: TenantContext) -> None:
        """Add the common label sizes."""
        await seed_stock(tenant_ctx.connection, tenant_id=tenant_ctx.tenant_id)

    async def on_upgrade(self, tenant_ctx: TenantContext, from_version: str) -> None:
        """Add the sizes a newer version ships."""
        del from_version
        await seed_stock(tenant_ctx.connection, tenant_id=tenant_ctx.tenant_id)


module = LabelsModule()
