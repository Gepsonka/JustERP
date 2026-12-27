"""Session endpoints: tenant switching for multi-tenant users (§15.1)."""

from __future__ import annotations

from uuid import UUID

from erp_core import db
from erp_core.deps import CurrentContext
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict

from erp_api.ratelimit import require_rate_limit

router = APIRouter(
    prefix="/api/v1/session", tags=["session"], dependencies=[Depends(require_rate_limit)]
)


class SwitchTenantRequest(BaseModel):
    """Target tenant to make active. Unknown fields are rejected."""

    model_config = ConfigDict(extra="forbid")

    tenant_id: UUID


class TenantMembership(BaseModel):
    """One tenant the calling user holds a role in (§15.1)."""

    model_config = ConfigDict(extra="forbid")

    id: UUID
    name: str
    slug: str
    current: bool
    #: The caller's default company in this tenant (issue #109): the app
    #: shell resolves the company theme and brand layers from it, so no
    #: second boot request is needed. Null when the caller never picked one.
    default_company_id: UUID | None = None
    #: The time zone that applies to the caller in this tenant: from their
    #: profile, else from their company. Null: the browser's.
    time_zone: str | None = None


@router.get(
    "/tenants",
    response_model=list[TenantMembership],
    summary="List the caller's tenant memberships",
    description=(
        "Returns the tenants the calling user holds a role in (tenant id, "
        "name and slug, plus which one is active, the caller's default "
        "company in it and the time zone that applies to them: their own, else "
        "the company's, else null), so the tenant switcher can offer a pick list "
        "instead of a raw UUID input."
    ),
    responses={
        200: {"description": "Membership list."},
        401: {"description": "Missing or invalid token."},
    },
)
async def list_tenants(ctx: CurrentContext) -> list[TenantMembership]:
    """List ``ctx``'s tenant memberships for the switcher (§15.1)."""
    if ctx.principal_type != "user":
        return []
    try:
        user_uuid = UUID(ctx.user_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token subject",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    memberships = await db.list_user_tenants(user_uuid)
    return [
        TenantMembership(
            id=row["id"],
            name=row["name"],
            slug=row["slug"],
            current=str(row["id"]) == ctx.tenant_id,
            default_company_id=row["default_company_id"],
            time_zone=row["time_zone"],
        )
        for row in memberships
    ]


@router.post(
    "/switch-tenant",
    status_code=204,
    summary="Switch the active tenant",
    description=(
        "Checks membership in the requested tenant, updates "
        "`core.user.active_tenant_id`, and returns 204 with no body. "
        "The client must then fetch a fresh access token (`GET /auth/token`) so the next "
        "JWT carries the new `tenant_id` (and roles) claim. "
        "Service accounts are bound to one tenant and cannot switch (401); "
        "a user switching to a tenant they are not a member of gets 403 "
        "(401 is reserved for a missing or invalid token, which may trigger "
        "sign-out logic in clients)."
    ),
    responses={
        204: {"description": "Active tenant switched."},
        401: {"description": "Missing or invalid token."},
        403: {"description": "Not a member of the requested tenant."},
        422: {"description": "Request body is not a valid tenant id."},
    },
)
async def switch_tenant(body: SwitchTenantRequest, ctx: CurrentContext) -> None:
    """Switch ``ctx``'s active tenant to ``body.tenant_id`` (§15.1)."""
    if ctx.principal_type != "user":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Service accounts cannot switch tenants",
            headers={"WWW-Authenticate": "Bearer"},
        )
    try:
        user_uuid = UUID(ctx.user_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token subject",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    try:
        # Scope the transaction to the *target* tenant: opening it already
        # proves membership there, and the update below is then confined to
        # that tenant by the engine's tenant_id predicate.
        async with db.engine_transaction_for(
            user_id=ctx.user_id,
            tenant_id=str(body.tenant_id),
            principal_type="user",
        ) as tx:
            await db.update_active_tenant(tx, user_id=user_uuid, tenant_id=body.tenant_id)
    except db.MembershipRevokedError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Not a member of the requested tenant",
        ) from exc
