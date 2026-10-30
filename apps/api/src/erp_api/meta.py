"""Compiled metadata endpoints (``ARCHITECTURE.md`` §12).

``GET /api/v1/meta/{entity}`` serves the compiled document the frontend
renders an entity from; ``GET /api/v1/meta/{entity}/views/{view_type}``
serves one compiled view layout. Both carry an ``ETag`` built from the
metadata version plus the tenant's customization state, so an unchanged
client cache costs a single 304.
"""

from __future__ import annotations

from uuid import UUID

from erp_core import errors
from erp_core.deps import CurrentContext, TransactionContext
from erp_core.metadata.compiler import CompiledEntity, CompiledView, get_compiled_entity
from fastapi import Request, Response
from fastapi.responses import JSONResponse
from fastapi.routing import APIRouter

router = APIRouter(prefix="/api/v1/meta", tags=["meta"])


async def _compiled_for_request(
    entity: str, ctx: CurrentContext, tx: TransactionContext
) -> tuple[CompiledEntity, str]:
    # TODO(#26): permission checks do not exist yet. Any authenticated
    # tenant member may read compiled metadata; per-entity rules arrive
    # with the permission engine.
    return await get_compiled_entity(tx, tenant_id=UUID(ctx.tenant_id), entity_key=entity)


def _not_modified_response(request: Request, etag: str) -> Response | None:
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"ETag": etag})
    return None


@router.get(
    "/{entity}",
    response_model=CompiledEntity,
    responses={
        304: {"description": "Compiled metadata unchanged (ETag match)"},
        404: {"description": "Unknown entity"},
    },
)
async def read_entity_metadata(
    entity: str, request: Request, ctx: CurrentContext, tx: TransactionContext
) -> CompiledEntity | Response:
    """Return the compiled metadata document for one entity (§7.5, §12)."""
    document, etag = await _compiled_for_request(entity, ctx, tx)
    cached = _not_modified_response(request, etag)
    if cached is not None:
        return cached
    return JSONResponse(content=document.model_dump(mode="json"), headers={"ETag": etag})


@router.get(
    "/{entity}/views/{view_type}",
    response_model=CompiledView,
    responses={
        304: {"description": "Compiled view unchanged (ETag match)"},
        404: {"description": "Unknown entity or view type"},
    },
)
async def read_entity_view(
    entity: str, view_type: str, request: Request, ctx: CurrentContext, tx: TransactionContext
) -> CompiledView | Response:
    """Return one compiled view layout for an entity (§12)."""
    document, etag = await _compiled_for_request(entity, ctx, tx)
    view = document.views.get(view_type)
    if view is None:
        raise errors.NotFound(f"Unknown view {entity!r} type {view_type!r}")
    cached = _not_modified_response(request, etag)
    if cached is not None:
        return cached
    return JSONResponse(content=view.model_dump(mode="json"), headers={"ETag": etag})
