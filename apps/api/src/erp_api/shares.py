"""Document sharing endpoints (issue #92, slice 1).

``POST /api/v1/shares`` shares one document with a user (or with every
tenant member) outside the recipient's roles; ``GET`` lists a document's
shares and ``DELETE`` revokes one. Sharing needs the ``share`` right on
the document, which must be visible to the sharer, and (unless the sharer
is a System Manager) only rights the sharer holds on that document can be
granted. Every change is audited by the ``core.doc_share`` trigger
(§19) and applies on the next request. Notifications ride issue #54.
"""

from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from erp_core import errors
from erp_core.data import delete, insert
from erp_core.deps import CurrentContext, TransactionContext
from erp_core.engine import EngineHandle
from erp_core.metadata.compiler import get_compiled_entity
from erp_core.permissions import PermissionBundle, forbidden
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
    right_held,
)
from erp_api.resource.read import read_document

router = APIRouter(
    prefix="/api/v1/shares", tags=["shares"], dependencies=[Depends(require_rate_limit)]
)


RegistriesContext = Annotated[EngineRegistries, Depends(get_engine_registries)]

_SYSTEM_MANAGER = "System Manager"

# Share flag → role right the granter must hold themselves (unless they
# are a System Manager). Read is implied by every share and needs nothing
# beyond the ``share`` right that gates the endpoint itself.
_GRANTABLE: tuple[tuple[str, str], ...] = (("can_write", "write"), ("can_submit", "submit"))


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
    engine: EngineHandle, grants: PermissionBundle, entity_key: str, document_id: UUID
) -> tuple[dict[str, Any], CompiledRequest]:
    """The document, for a caller who may read it (404) and pass it on (403)."""
    await _ensure_any_grant(
        grants, engine=engine, entity_key=entity_key, right="share", document_id=document_id
    )
    document = await read_document(engine, entity_key, document_id)
    request, _ = await _read_spec(engine.tx, engine.tenant_id, entity_key)
    if not await right_held(engine, grants, request, document, "share"):
        raise forbidden(entity_key, "share")
    return document, request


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
    document, request = await _require_sharer(engine, grants, body.entity_key, body.document_id)
    # Nobody passes on more than they hold on this very document, unless
    # they are a System Manager.
    if _SYSTEM_MANAGER not in engine.roles:
        for flag, right in (*_GRANTABLE, ("can_share", "share")):
            if getattr(body, flag) and not await right_held(
                engine, grants, request, document, right
            ):
                raise forbidden(body.entity_key, right)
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
    await _require_sharer(engine, grants, entity_key, document_id)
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
        404: {"description": "Unknown share or document."},
    },
)
async def delete_share(
    share_id: UUID,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
) -> Response:
    """Revoke one share; needs the ``share`` right on its document."""
    engine = _engine(ctx, tx, registries)
    row = await tx.connection.fetchrow(
        "SELECT id, entity_key, document_id FROM core.doc_share WHERE id = $1 AND tenant_id = $2",
        share_id,
        engine.tenant_id,
    )
    if row is None:
        raise errors.NotFound(f"Unknown share {share_id}")
    entity_key = str(row["entity_key"])
    await get_compiled_entity(tx, tenant_id=engine.tenant_id, entity_key=entity_key)
    grants = await _bundle_for(engine, entity_key)
    try:
        await _require_sharer(engine, grants, entity_key, row["document_id"])
    except errors.NotFound:  # Never name the hidden document.
        raise errors.NotFound(f"Unknown share {share_id}") from None
    await delete(tx.connection, DOC_SHARE, share_id)
    return Response(status_code=204)
