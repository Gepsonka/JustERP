"""Document sharing endpoints (issue #92, slice 1).

``POST /api/v1/shares`` shares one document with a user (or with every
tenant member) outside the recipient's roles; ``GET`` lists a document's
shares and ``DELETE`` revokes one. Sharing needs the ``share`` right on
the document, which must be visible to the sharer, and (unless the sharer
is a System Manager) a share gives nothing the sharer could not do to that
document and its rows. Every change is audited by the ``core.doc_share`` trigger
(§19) and applies on the next request. Notifications ride issue #54.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Annotated, Any, Literal
from uuid import UUID

from erp_core import errors
from erp_core.data import delete, insert
from erp_core.deps import CurrentContext, TransactionContext
from erp_core.engine import EngineHandle
from erp_core.metadata.compiler import get_compiled_entity
from erp_core.permissions import (
    PermissionBundle,
    can,
    forbidden,
    forbidden_document,
    granted_permlevels,
    share_allows,
)
from erp_core.registries import EngineRegistries, get_engine_registries
from erp_core.tables import DOC_SHARE
from fastapi import Depends, Query
from fastapi.responses import JSONResponse, Response
from fastapi.routing import APIRouter
from pydantic import BaseModel

from erp_api.ratelimit import require_rate_limit
from erp_api.resource.common import _check_entity_key
from erp_api.resource.compiled import (
    CompiledRequest,
    _bundle_for,
    _ensure_any_grant,
    _read_spec,
    level0_field_names,
    right_held,
)
from erp_api.resource.read import read_document

router = APIRouter(
    prefix="/api/v1/shares", tags=["shares"], dependencies=[Depends(require_rate_limit)]
)


RegistriesContext = Annotated[EngineRegistries, Depends(get_engine_registries)]

_SYSTEM_MANAGER = "System Manager"

# Share flag → right on the document the granter must hold themselves (unless
# they are a System Manager). ``read``, implied by every share, and ``write``
# open fields as well: :func:`_require_base_fields` checks those.
_GRANTABLE: tuple[tuple[str, str], ...] = (("can_submit", "submit"), ("can_share", "share"))


class ShareCreate(BaseModel):
    """One share grant (recipient null shares with everyone in the tenant)."""

    entity_key: str
    document_id: UUID
    shared_with_user_id: UUID | None = None
    can_write: bool = False
    can_submit: bool = False
    can_share: bool = False


class ShareOut(BaseModel):
    """One stored share row."""

    id: UUID
    entity_key: str
    document_id: UUID
    shared_with_user_id: UUID | None
    can_write: bool
    can_submit: bool
    can_share: bool
    created_by: UUID | None
    created_at: str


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


async def _require_sharer(
    engine: EngineHandle, grants: PermissionBundle, document: dict[str, Any]
) -> CompiledRequest:
    """403 unless the caller may pass on this document, which they can read."""
    entity_key = grants.entity_key
    await _ensure_any_grant(
        grants, engine=engine, entity_key=entity_key, right="share", document_id=document["id"]
    )
    request, _ = await _read_spec(engine.tx, engine.tenant_id, entity_key)
    if not await right_held(engine, grants, request, document, "share"):
        raise forbidden_document(entity_key, "share")
    return request


async def _require_base_fields(
    engine: EngineHandle,
    grants: PermissionBundle,
    request: CompiledRequest,
    document: dict[str, Any],
    right: Literal["read", "write"],
) -> None:
    """403 unless the caller holds all that a share with ``right`` opens.

    That is every field of permission level 0, in the document and in the rows
    of its level-0 tables. A share they have themselves gives them the same;
    a role must grant ``right`` at level 0 on the document and on each row type.
    """
    entity_key = grants.entity_key
    if await share_allows(
        engine.permissions,
        engine.tx.connection,
        tenant_id=engine.tenant_id,
        user_id=engine.user_id,
        entity_key=entity_key,
        right=right,
        document_id=document["id"],
    ):
        return
    level0 = tuple(row for row in grants.permissions if row.permlevel == 0)
    if not can(
        replace(grants, permissions=level0),
        roles=engine.roles,
        user_id=str(engine.user_id),
        entity_key=entity_key,
        right=right,
        doc=document,
    ) or not await right_held(engine, grants, request, document, right):
        raise forbidden_document(entity_key, right)
    spec = request.spec
    tables = spec.writable_child_targets if right == "write" else spec.child_targets
    for name in sorted(tables.keys() & level0_field_names(request.entity)):
        rows = await _bundle_for(engine, tables[name])
        levels = granted_permlevels(rows, roles=engine.roles, entity_key=tables[name], right=right)
        if 0 not in levels:
            raise forbidden(tables[name], right)


def _row_to_out(row: dict[str, object]) -> dict[str, object]:
    return {
        "id": str(row["id"]),
        "entity_key": row["entity_key"],
        "document_id": str(row["document_id"]),
        "shared_with_user_id": str(row["shared_with_user_id"])
        if row["shared_with_user_id"] is not None
        else None,
        "can_write": bool(row["can_write"]),
        "can_submit": bool(row["can_submit"]),
        "can_share": bool(row["can_share"]),
        "created_by": str(row["created_by"]) if row["created_by"] is not None else None,
        "created_at": str(row["created_at"]),
    }


@router.post(
    "",
    response_model=ShareOut,
    status_code=201,
    responses={
        400: {"description": "Unknown entity, document, or user."},
        403: {"description": "Missing the share right or granting an unheld right."},
        404: {"description": "Unknown entity or document."},
    },
)
async def create_share(
    body: ShareCreate,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
) -> JSONResponse:
    """Share one document with a user (or everyone), outside their roles."""
    _check_entity_key(body.entity_key)
    engine = _engine(ctx, tx, registries)
    # Unknown entities (or blocked modules) reject before any other check.
    await get_compiled_entity(tx, tenant_id=engine.tenant_id, entity_key=body.entity_key)
    grants = await _bundle_for(engine, body.entity_key)
    await _ensure_any_grant(grants, engine=engine, entity_key=body.entity_key, right="share")
    if grants.is_child:
        raise errors.ValidationError(
            f"Cannot share {body.entity_key} directly: rows follow their parent document",
            field_errors=[{"field": "entity_key", "message": "share the parent document instead"}],
        )
    document = await read_document(engine, body.entity_key, body.document_id)
    request = await _require_sharer(engine, grants, document)
    # Nobody passes on more than they hold on this very document, unless
    # they are a System Manager.
    if _SYSTEM_MANAGER not in engine.roles:
        await _require_base_fields(engine, grants, request, document, "read")
        if body.can_write:
            await _require_base_fields(engine, grants, request, document, "write")
        for flag, right in _GRANTABLE:
            if getattr(body, flag) and not await right_held(
                engine, grants, request, document, right
            ):
                raise forbidden_document(body.entity_key, right)
    if body.shared_with_user_id is not None:
        member = await tx.connection.fetchval(
            'SELECT id FROM core."user" WHERE id = $1 AND active_tenant_id = $2',
            body.shared_with_user_id,
            engine.tenant_id,
        )
        if member is None:
            raise errors.ValidationError(
                f"Unknown user {body.shared_with_user_id}",
                field_errors=[
                    {"field": "shared_with_user_id", "message": "not a member of this tenant"}
                ],
            )
    try:
        row = await insert(
            tx.connection,
            DOC_SHARE,
            {
                "entity_key": body.entity_key,
                "document_id": body.document_id,
                "shared_with_user_id": body.shared_with_user_id,
                "can_write": body.can_write,
                "can_submit": body.can_submit,
                "can_share": body.can_share,
                "created_by": engine.user_id,
            },
        )
    except Exception as exc:
        if "uq_doc_share_user" in str(exc):
            raise errors.ValidationError(
                "This document is already shared with that recipient",
                field_errors=[{"field": "shared_with_user_id", "message": "duplicate share"}],
            ) from exc
        raise
    return JSONResponse(status_code=201, content=_row_to_out(row))


@router.get(
    "",
    responses={
        400: {"description": "Bad entity key."},
        403: {"description": "Missing the share right."},
        404: {"description": "Unknown entity or document."},
    },
)
async def list_shares(
    entity_key: Annotated[str, Query()],
    document_id: Annotated[UUID, Query()],
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
) -> JSONResponse:
    """List one document's shares; needs the ``share`` right on that document."""
    _check_entity_key(entity_key)
    engine = _engine(ctx, tx, registries)
    await get_compiled_entity(tx, tenant_id=engine.tenant_id, entity_key=entity_key)
    grants = await _bundle_for(engine, entity_key)
    document = await read_document(engine, entity_key, document_id)
    await _require_sharer(engine, grants, document)
    rows = await tx.connection.fetch(
        "SELECT id, entity_key, document_id, shared_with_user_id,"
        " can_write, can_submit, can_share, created_by, created_at"
        " FROM core.doc_share WHERE tenant_id = $1 AND entity_key = $2 AND document_id = $3"
        " ORDER BY created_at",
        engine.tenant_id,
        entity_key,
        document_id,
    )
    return JSONResponse(content=[_row_to_out(dict(row)) for row in rows])


@router.delete(
    "/{share_id}",
    responses={
        204: {"description": "Share revoked."},
        403: {"description": "Missing the share right."},
        404: {"description": "Unknown share."},
    },
)
async def delete_share(
    share_id: UUID,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
) -> Response:
    """Revoke one share; needs the ``share`` right on its document."""
    # Somebody who cannot read the document gets the answer for an unknown share.
    engine = _engine(ctx, tx, registries)
    row = await tx.connection.fetchrow(
        "SELECT id, entity_key, document_id FROM core.doc_share WHERE id = $1 AND tenant_id = $2",
        share_id,
        engine.tenant_id,
    )
    if row is None:
        raise errors.NotFound(f"Unknown share {share_id}")
    entity_key = str(row["entity_key"])
    try:
        document = await read_document(engine, entity_key, row["document_id"])
    except (errors.NotFound, errors.PermissionDenied):
        raise errors.NotFound(f"Unknown share {share_id}") from None
    await _require_sharer(engine, await _bundle_for(engine, entity_key), document)
    await delete(tx.connection, DOC_SHARE, share_id)
    return Response(status_code=204)
