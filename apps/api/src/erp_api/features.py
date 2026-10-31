"""Tenant feature availability (``ARCHITECTURE.md`` §9.12).

``GET /api/v1/meta/features`` feeds the web shell's ``useFeature`` /
``<IfFeature>`` gating: every feature the build provides with its
per-tenant verdict (available plus the provider, or the reason it is
not). Readable by any tenant member; the ``ETag`` hashes the tenant's
enabled modules plus the verdicts, so enabling a module or changing its
configuration invalidates shell caches with a single 304.
"""

from __future__ import annotations

import hashlib
import json
from typing import Annotated
from uuid import UUID

from erp_core.deps import CurrentContext, TransactionContext
from erp_core.modules.features import FeaturesView
from fastapi import Depends, Request
from fastapi.responses import JSONResponse
from fastapi.routing import APIRouter
from pydantic import BaseModel, Field

from erp_api.ratelimit import require_rate_limit
from erp_api.registries import EngineRegistries, get_engine_registries

router = APIRouter(prefix="/api/v1/meta", tags=["meta"], dependencies=[Depends(require_rate_limit)])

RegistriesContext = Annotated[EngineRegistries, Depends(get_engine_registries)]


class FeatureStateOut(BaseModel):
    """One feature's per-tenant verdict (matches engine-web's schema)."""

    id: str = Field(min_length=1)
    available: bool = False
    provider: str | None = None
    reason: str | None = None


class FeaturesResponse(BaseModel):
    """Every feature the build provides, with this tenant's verdicts."""

    features: list[FeatureStateOut] = Field(default_factory=list)


async def build_features(
    tx: TransactionContext,
    registries: EngineRegistries,
    *,
    tenant_id: UUID,
) -> FeaturesResponse:
    """Compute per-tenant verdicts for every feature the build provides.

    Known features union the frozen registry (code-registered callables
    plus manifest-declared entries pre-registered at startup) with the
    manifests' own ``provides.features``, so a metadata-only module's
    flags show up even where no provider callable exists. Enablement
    reads ``meta.tenant_module`` on the request transaction.
    """
    rows = await tx.connection.fetch(
        "SELECT module FROM meta.tenant_module WHERE tenant_id = $1 AND state = 'enabled'",
        tenant_id,
    )
    enabled = {str(row["module"]) for row in rows}
    known = set(registries.features.features())
    for manifest in registries.manifests.values():
        known.update(manifest.provides_features)
    view = FeaturesView(
        tenant_id=str(tenant_id),
        registry=registries.features,
        manifests=registries.manifests,
        enabled=enabled,
    )
    states = [
        FeatureStateOut(
            id=feature,
            available=(verdict := await view.status(feature)).available,
            provider=verdict.provider,
            reason=verdict.reason,
        )
        for feature in sorted(known)
    ]
    return FeaturesResponse(features=states)


@router.get(
    "/features",
    response_model=FeaturesResponse,
    responses={304: {"description": "Feature verdicts unchanged (ETag match)"}},
)
async def read_features(
    request: Request,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
) -> JSONResponse:
    """Return this tenant's feature verdicts for shell gating (§9.12)."""
    response = await build_features(tx, registries, tenant_id=UUID(ctx.tenant_id))
    # Tenant-scoped without leaking the tenant id into the header: the id
    # salts the hash, so two tenants never share a validator even when
    # their verdicts match.
    fingerprint = hashlib.sha256(
        f"{ctx.tenant_id}:".encode()
        + json.dumps(response.model_dump(mode="json", exclude_none=True), sort_keys=True).encode()
    ).hexdigest()[:16]
    etag = f'"{fingerprint}"'
    if request.headers.get("if-none-match") == etag:
        return JSONResponse(status_code=304, content=None, headers={"ETag": etag})
    return JSONResponse(
        content=response.model_dump(mode="json", exclude_none=True), headers={"ETag": etag}
    )
