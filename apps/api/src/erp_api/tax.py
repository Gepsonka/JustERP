"""Kernel tax provider catalog (issue #63).

``GET /api/v1/tax/providers`` lists the providers this build registers so
the kernel Tax Settings form can render a generic select. The kernel never
names a country module: a provider is discovered from its
``tax.provider.<code>`` feature/service and labelled with the providing
module's manifest title. Availability is the tenant-scoped feature verdict,
so a disabled pack is visible but marked unavailable instead of vanishing.
"""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from erp_core.deps import CurrentContext, TransactionContext
from erp_core.permissions import require_permission
from erp_core.tax import (
    PROVIDER_FEATURE_PREFIX,
    SIMPLE_PROVIDER_CODE,
    TAX_SETTINGS_ENTITY,
    provider_service_name,
)
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from erp_api.ratelimit import require_rate_limit
from erp_core.registries import EngineRegistries, get_engine_registries
from erp_api.tenant_scope import feature_view

router = APIRouter(
    prefix="/api/v1/tax",
    tags=["tax"],
    dependencies=[Depends(require_rate_limit)],
)

RegistriesContext = Annotated[EngineRegistries, Depends(get_engine_registries)]


class TaxProviderOut(BaseModel):
    """One selectable tax provider."""

    code: str = Field(min_length=1)
    label: str = Field(min_length=1)
    available: bool = False
    reason: str | None = None


class TaxProvidersResponse(BaseModel):
    """Every provider in this build, with the tenant's verdicts."""

    providers: list[TaxProviderOut] = Field(default_factory=list)


@router.get(
    "/providers",
    response_model=TaxProvidersResponse,
    dependencies=[Depends(require_permission(TAX_SETTINGS_ENTITY, "read"))],
)
async def list_tax_providers(
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
) -> TaxProvidersResponse:
    """List registered providers and whether this tenant may use them."""
    tenant_id = UUID(ctx.tenant_id)
    view = await feature_view(tx, tenant_id=tenant_id, registries=registries)
    providers = [
        TaxProviderOut(
            code=SIMPLE_PROVIDER_CODE,
            label="Simple percentage",
            available=True,
        )
    ]
    for feature in sorted(registries.features.features()):
        if not feature.startswith(PROVIDER_FEATURE_PREFIX):
            continue
        code = feature[len(PROVIDER_FEATURE_PREFIX) :]
        if not code or registries.services.optional(provider_service_name(code)) is None:
            continue
        record = registries.features.provider_of(feature)
        module = record.module if record is not None else ""
        manifest = registries.manifests.get(module)
        label = (manifest.title if manifest is not None and manifest.title else None) or code
        verdict = await view.status(feature)
        providers.append(
            TaxProviderOut(
                code=code,
                label=label,
                available=verdict.available,
                reason=verdict.reason,
            )
        )
    return TaxProvidersResponse(providers=providers)
