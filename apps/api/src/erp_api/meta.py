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
from typing import Any
from uuid import UUID

from erp_core import errors
from erp_core.deps import CurrentContext, TransactionContext, allow_service_accounts
from erp_core.i18n.metadata_labels import label_catalogs, localize_compiled_entity
from erp_core.metadata.compiler import CompiledEntity, CompiledView, get_compiled_entity
from erp_core.permissions import (
    PermissionBundle,
    PermissionStore,
    fillable_fields,
    forbidden,
    readable_fields,
    require_module_allowed,
    writable_fields,
)
from fastapi import Depends, Request, Response
from fastapi.responses import JSONResponse
from fastapi.routing import APIRouter

from erp_api.i18n import caller_language, fetch_string_overrides
from erp_api.ratelimit import require_rate_limit
from erp_api.resource.compiled import hidden_columns, read_only_names

router = APIRouter(prefix="/api/v1/meta", tags=["meta"], dependencies=[Depends(require_rate_limit)])


async def _compiled_for_request(
    entity: str, ctx: CurrentContext, tx: TransactionContext, request: Request
) -> tuple[dict[str, Any], str, str]:
    # ``read`` on the entity gates the compiled document (issue #26); the
    # field list is filtered to the caller's permlevels. A module profile
    # blocking the entity's module denies first (issue #92).
    document, etag = await get_compiled_entity(tx, tenant_id=UUID(ctx.tenant_id), entity_key=entity)
    store = PermissionStore.for_context(ctx)
    await require_module_allowed(
        tx,
        store,
        tenant_id=UUID(ctx.tenant_id),
        user_id=UUID(ctx.user_id),
        entity_key=entity,
    )
    bundle = await store.for_entity(tx.connection, tenant_id=UUID(ctx.tenant_id), entity_key=entity)
    grants = bundle.for_roles(ctx.roles)
    if not any("read" in row.rights for row in grants):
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
    # Labels resolve at the edge (issue #254 §4): tenant overrides, then
    # catalogs keyed by metadata path, then the compiled source text. The
    # shared compiled cache is never multiplied by language; the language
    # joins the ETag instead, so each language caches separately.
    language = await caller_language(request, ctx, tx)
    overrides = await fetch_string_overrides(
        tx.connection, tenant_id=tx.tenant_id, entity_key=entity, language=language
    )
    localized = localize_compiled_entity(
        filtered.model_dump(mode="json"),
        entity_key=entity,
        language=language,
        catalogs=label_catalogs(entity, language),
        overrides=overrides,
    )
    if document.workflow_problem is not None:
        localized["workflow_problem"] = document.workflow_problem.text(language)
    # Caller rights for the UI gate (issue #272): owner-blind role
    # grants, the same check the lifecycle routes enforce through
    # ``_ensure_any_grant`` minus per-document shares. Record rules and
    # ``if_owner`` stay server-side (403 on the click), so entity meta
    # can never promise a row the query layer will hide. The role suffix
    # already in the ETag below invalidates the cache when roles change.
    rights = {
        right: any(right in row.rights for row in grants)
        for right in ("create", "write", "delete", "submit", "cancel", "export")
    }
    # Importing takes a field to fill, not only the right to create. It is for people:
    # the routes are closed to service accounts, whatever their scopes (ADR 0014).
    rights["import"] = (
        ctx.account is None
        and rights["create"]
        and bool(
            writable_fields(
                bundle,
                roles=ctx.roles,
                entity_key=entity,
                fields=[
                    (item.name, item.permlevel)
                    for item in document.fields
                    if not item.read_only and item.type not in ("computed", "table")
                ],
            )
        )
    )
    localized["caller_rights"] = rights
    read_only = await read_only_names(
        tx,
        store,
        roles=ctx.roles,
        compiled=document,
        readable=allowed,
        writable=fillable_fields(
            bundle,
            roles=ctx.roles,
            entity_key=entity,
            fields=[(item.name, item.permlevel) for item in document.fields],
        ),
    )
    localized["caller_read_only_fields"] = read_only
    hidden = await hidden_columns(tx, store, roles=ctx.roles, compiled=filtered)
    for item in localized["fields"]:
        if names := hidden.get(item["name"]):
            columns = item["options"]["fields"]
            item["options"]["fields"] = [one for one in columns if one["name"] not in names]
    # Not the roles alone: a role can gain or lose a right.
    caller = [
        *sorted(ctx.roles),
        *sorted(allowed),
        str(rights),
        str(read_only),
        *(f"{table}.{name}" for table in sorted(hidden) for name in sorted(hidden[table])),
    ]
    roles_suffix = hashlib.sha256(",".join(caller).encode()).hexdigest()[:8]
    return localized, f"{etag}.{roles_suffix}.{language}", language


async def _bundle_for_request(
    ctx: CurrentContext, tx: TransactionContext, entity_key: str
) -> PermissionBundle:
    return await PermissionStore.for_context(ctx).for_entity(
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
@allow_service_accounts
async def read_entity_metadata(
    entity: str, request: Request, ctx: CurrentContext, tx: TransactionContext
) -> CompiledEntity | Response:
    """Return the compiled metadata document for one entity (§7.5, §12)."""
    document, etag, language = await _compiled_for_request(entity, ctx, tx, request)
    cached = _not_modified_response(request, etag)
    if cached is not None:
        return cached
    return JSONResponse(content=document, headers={"ETag": etag, "Content-Language": language})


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
    document, etag, language = await _compiled_for_request(entity, ctx, tx, request)
    views = document.get("views", {}) if isinstance(document, dict) else {}
    view = views.get(view_type)
    if view is None:
        raise errors.NotFound(
            f"Unknown view {entity!r} type {view_type!r}",
            code="not_found",
            params={"entity": entity},
        )
    cached = _not_modified_response(request, etag)
    if cached is not None:
        return cached
    return JSONResponse(content=view, headers={"ETag": etag, "Content-Language": language})
