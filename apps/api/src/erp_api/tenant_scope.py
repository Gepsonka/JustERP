"""Tenant-scoped feature helpers shared by kernel catalogs (issue #64)."""

from __future__ import annotations

from uuid import UUID

from erp_core.deps import TransactionContext
from erp_core.modules.features import FeaturesView

from erp_core.registries import EngineRegistries

__all__ = ["enabled_modules", "feature_view"]


async def enabled_modules(tx: TransactionContext, tenant_id: UUID) -> set[str]:
    """Modules enabled for one tenant (kernel rows filtered out)."""
    rows = await tx.connection.fetch(
        "SELECT module FROM meta.tenant_module WHERE tenant_id = $1 AND state = 'enabled'",
        tenant_id,
    )
    return {str(row["module"]) for row in rows} - {"core"}


async def feature_view(
    tx: TransactionContext, *, tenant_id: UUID, registries: EngineRegistries
) -> FeaturesView:
    """The request's tenant-scoped feature verdict view."""
    return FeaturesView(
        tenant_id=str(tenant_id),
        registry=registries.features,
        manifests=registries.manifests,
        enabled=await enabled_modules(tx, tenant_id),
    )
