"""Compiled metadata endpoints (``ARCHITECTURE.md`` §12).

``GET /api/v1/meta/{entity}`` serves the compiled document the frontend
renders an entity from; ``GET /api/v1/meta/{entity}/views/{view_type}``
serves one compiled view layout. Both carry an ``ETag`` built from the
metadata version plus the tenant's customization state, so an unchanged
client cache costs a single 304. The entity document needs the ``read``
grant (403 otherwise) and only lists fields at or below the caller's
permlevel; the ETag carries a roles suffix so two roles never share a
cached field list.
"""

from __future__ import annotations

import hashlib
from uuid import UUID

from erp_core import errors
from erp_core.deps import CurrentContext, TransactionContext
from erp_core.metadata.compiler import CompiledEntity, CompiledView, get_compiled_entity
from erp_core.permissions import (
    PermissionBundle,
    PermissionStore,
    forbidden,
    readable_fields,
    require_module_allowed,
)
from fastapi import Depends, Request, Response
from fastapi.responses import JSONResponse
from fastapi.routing import APIRouter

from erp_api.ratelimit import require_rate_limit

router = APIRouter(prefix="/api/v1/meta", tags=["meta"], dependencies=[Depends(require_rate_limit)])


async def _compiled_for_request(
    entity: str, ctx: CurrentContext, tx: TransactionContext
) -> tuple[CompiledEntity, str]:
    # ``read`` on the entity gates the compiled document (issue #26); the
    # field list is filtered to the caller's permlevels. A module profile
    # blocking the entity's module denies first (issue #92).
    document, etag = await get_compiled_entity(tx, tenant_id=UUID(ctx.tenant_id), entity_key=entity)
    store = PermissionStore()
    await require_module_allowed(
        tx,
        store,
        tenant_id=UUID(ctx.tenant_id),
        user_id=UUID(ctx.user_id),
        entity_key=entity,
    )
    bundle = await store.for_entity(
        tx.connection, tenant_id=UUID(ctx.tenant_id), entity_key=entity
    )
    if not any(row.role in set(ctx.roles) and "read" in row.rights for row in bundle.permissions):
        raise forbidden(entity, "read")
    allowed = set(
        readable_fields(
            bundle,
            roles=ctx.roles,
            entity_key=entity,
            fields=[(item.name, item.permlevel) for item in document.fields],
        )
    )
    filtered = document.model_copy(
        update={"fields": [item for item in document.fields if item.name in allowed]}
    )
    roles_suffix = hashlib.sha256(",".join(sorted(ctx.roles)).encode()).hexdigest()[:8]
    return filtered, f"{etag}.{roles_suffix}"


async def _bundle_for_request(
    ctx: CurrentContext, tx: TransactionContext, entity_key: str
) -> PermissionBundle:
    from erp_core.permissions import PermissionStore

    return await PermissionStore().for_entity(
        tx.connection, tenant_id=UUID(ctx.tenant_id), entity_key=entity_key
    )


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
