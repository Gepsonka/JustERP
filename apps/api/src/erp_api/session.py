"""Session endpoints: tenant switching for multi-tenant users (§15.1)."""

from __future__ import annotations

from uuid import UUID

from erp_core import db
from erp_core.deps import CurrentContext
from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, ConfigDict

router = APIRouter(prefix="/api/v1/session", tags=["session"])


class SwitchTenantRequest(BaseModel):
    """Target tenant to make active. Unknown fields are rejected."""

    model_config = ConfigDict(extra="forbid")

    tenant_id: UUID


@router.post(
    "/switch-tenant",
    status_code=204,
    summary="Switch the active tenant",
    description=(
        "Checks membership in the requested tenant, updates "
        "`core.user.active_tenant_id`, and returns 204 with no body. "
        "The client must then call Supabase `refreshSession()` so the next "
        "JWT carries the new `tenant_id` (and roles) claim. "
        "Service accounts are bound to one tenant and cannot switch (401)."
    ),
    responses={
        204: {"description": "Active tenant switched."},
        401: {"description": "Missing/invalid token, or not a member of the tenant."},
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
        # proves membership there (the §15.1 check rejects non-members with
        # 401), and the update below is then confined to that tenant by RLS.
        async with db.engine_transaction_for(
            user_id=ctx.user_id,
            tenant_id=str(body.tenant_id),
            principal_type="user",
        ) as tx:
            await db.update_active_tenant(tx, user_id=user_uuid, tenant_id=body.tenant_id)
    except db.MembershipRevokedError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not a member of the requested tenant",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    return None
