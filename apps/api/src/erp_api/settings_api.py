"""Per-tenant singleton settings documents (issue #37, ``ARCHITECTURE.md`` §20).

``GET /api/v1/settings/{entity}`` returns the tenant's document, creating
it from the field defaults on first read in the caller's transaction
(idempotent under concurrent first reads: ``INSERT ... ON CONFLICT DO
NOTHING`` on the ``(tenant_id)`` unique index from
``core.make_singleton``, then read the winner's row), and
``PATCH /api/v1/settings/{entity}`` updates it with optimistic locking
(``version``, 409 on conflict, same error shapes as the resource API).

Everything the resource API enforces applies: permissions and permlevels
(``read`` grant to GET, ``write`` grant to PATCH), record rules, value
validation against the compiled fields including custom fields, hooks,
naming, audit, outbox events (``created`` on the lazy creation, ``updated``
on change), the rate limit dependency, and tenant isolation. The timeline
and comments routes keep working on the singleton's document id.
"""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from erp_core.deps import CurrentContext, TransactionContext
from erp_core.tax import configured_provider_code
from fastapi import Depends, Request
from fastapi.responses import JSONResponse
from fastapi.routing import APIRouter

from erp_api.ratelimit import require_rate_limit
from erp_api.registries import EngineRegistries, get_engine_registries
from erp_api.resource.common import _json_body
from erp_api.resource.compiled import EngineHandle
from erp_api.resource.read import read_document
from erp_api.resource.write import ensure_settings_document, patch_document

router = APIRouter(
    prefix="/api/v1/settings", tags=["settings"], dependencies=[Depends(require_rate_limit)]
)


RegistriesContext = Annotated[EngineRegistries, Depends(get_engine_registries)]


def _engine(
    ctx: CurrentContext, tx: TransactionContext, registries: EngineRegistries
) -> EngineHandle:
    return EngineHandle(
        tx=tx,
        registries=registries,
        tenant_id=UUID(ctx.tenant_id),
        user_id=UUID(ctx.user_id),
        roles=tuple(ctx.roles),
    )


async def _show_effective_provider(
    document: dict[str, object],
    *,
    entity: str,
    engine: EngineHandle,
    registries: EngineRegistries,
    features: object,
) -> dict[str, object]:
    """Expose the effective tax provider while the row stores no choice."""
    if entity != "core.TaxSettings" or str(document.get("provider") or "").strip():
        return document
    document["provider"] = await configured_provider_code(
        engine.tx.connection,
        tenant_id=engine.tenant_id,
        services=registries.services,
        features=features,
    )
    return document


@router.get(
    "/{entity}",
    responses={
        400: {"description": "Not a singleton entity"},
        404: {"description": "Unknown entity"},
    },
)
async def read_settings(
    entity: str,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
) -> JSONResponse:
    """Read the tenant's singleton document, creating it from defaults on first read."""
    engine = _engine(ctx, tx, registries)
    document_id = await ensure_settings_document(engine, entity, right="read")
    document = await read_document(engine, entity, document_id)
    return JSONResponse(
        content=await _show_effective_provider(
            document,
            entity=entity,
            engine=engine,
            registries=registries,
            features=tx.features,
        )
    )


@router.patch(
    "/{entity}",
    responses={
        400: {"description": "Validation failed or version missing"},
        404: {"description": "Unknown entity"},
        409: {"description": "Stale version"},
    },
)
async def patch_settings(
    entity: str,
    request: Request,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
) -> JSONResponse:
    """Patch the tenant's singleton document; the body must carry the current ``version``."""
    body = await _json_body(request)
    engine = _engine(ctx, tx, registries)
    document_id = await ensure_settings_document(engine, entity, right="write")
    document = await patch_document(engine, entity, document_id, body)
    return JSONResponse(
        content=await _show_effective_provider(
            document,
            entity=entity,
            engine=engine,
            registries=registries,
            features=tx.features,
        )
    )
