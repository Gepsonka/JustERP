"""Tenant language settings (issue #254 §1): the tenant default language
and the optional allowed-language restriction.

``GET /api/v1/tenants/current`` shows the tenant's language settings;
``PATCH /api/v1/tenants/current`` updates them (tenant admin only, using
the same admin-role set as access management). The user's own
``language`` stays on the profile (``PATCH /api/v1/profile``) and is
validated against these settings.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from erp_core import errors
from erp_core.data import NOW, Table, update_where
from erp_core.deps import CurrentContext, TransactionContext
from fastapi import Depends
from fastapi.routing import APIRouter
from pydantic import BaseModel, ConfigDict

from erp_api.access import ADMIN_ROLES
from erp_api.i18n import fetch_tenant_language, validate_tenant_languages
from erp_api.ratelimit import require_rate_limit

#: ``core.tenant`` is keyed by its own ``id``, which is the tenant column.
TENANT = Table(
    "core.tenant",
    columns=("default_language", "allowed_languages", "modified_at"),
    tenant_column="id",
)

router = APIRouter(
    prefix="/api/v1/tenants", tags=["tenants"], dependencies=[Depends(require_rate_limit)]
)


class TenantLanguageOut(BaseModel):
    """The tenant's language settings (issue #254 §1)."""

    model_config = ConfigDict(extra="forbid")

    id: UUID
    name: str
    slug: str
    default_language: str | None
    allowed_languages: list[str] | None


class UpdateTenantLanguageIn(BaseModel):
    """New default language and/or allowed-language restriction."""

    model_config = ConfigDict(extra="forbid")

    default_language: str | None = None
    allowed_languages: list[str] | None = None


def _require_admin(ctx: CurrentContext) -> None:
    if not set(ctx.roles) & ADMIN_ROLES:
        from erp_core.permissions import forbidden

        raise forbidden("core.tenant", "write")


@router.get(
    "/current",
    response_model=TenantLanguageOut,
    summary="Show the tenant's language settings",
    description="Tenant default language and allowed-language restriction.",
    responses={401: {"description": "Missing or invalid token."}},
)
async def read_current_tenant(ctx: CurrentContext, tx: TransactionContext) -> TenantLanguageOut:
    """Show the current tenant's language settings."""
    tenant_id = UUID(ctx.tenant_id)
    default, configured = await fetch_tenant_language(tx.connection, tenant_id=tenant_id)
    row = await tx.connection.fetchrow(
        "SELECT id, name, slug FROM core.tenant WHERE id = $1", tenant_id
    )
    if row is None:
        raise errors.NotFound("Unknown tenant")
    return TenantLanguageOut(
        id=tenant_id,
        name=str(row["name"]),
        slug=str(row["slug"]),
        default_language=default,
        allowed_languages=configured,
    )


@router.patch(
    "/current",
    response_model=TenantLanguageOut,
    summary="Update the tenant's language settings",
    description=(
        "Tenant admin only: change the default language and/or restrict "
        "the allowed languages. The default must itself be allowed."
    ),
    responses={
        400: {"description": "Unsupported language or default outside the allowed set."},
        401: {"description": "Missing or invalid token."},
        403: {"description": "Missing an admin role."},
    },
)
async def update_current_tenant(
    body: UpdateTenantLanguageIn,
    ctx: CurrentContext,
    tx: TransactionContext,
) -> TenantLanguageOut:
    """Update the current tenant's default language / allowed list."""
    _require_admin(ctx)
    tenant_id = UUID(ctx.tenant_id)
    await _nothing_to_update(body)
    default, configured = await fetch_tenant_language(tx.connection, tenant_id=tenant_id)
    new_default, new_allowed = validate_tenant_languages(
        body.default_language if body.default_language is not None else default,
        body.allowed_languages if body.allowed_languages is not None else configured,
    )
    # validate_tenant_languages normalizes; write only what the caller sent.
    changes: dict[str, Any] = {"modified_at": NOW}
    if body.default_language is not None:
        changes["default_language"] = new_default
    if body.allowed_languages is not None:
        changes["allowed_languages"] = new_allowed
    await update_where(tx.connection, TENANT, changes, {})
    return await read_current_tenant(ctx, tx)


async def _nothing_to_update(body: UpdateTenantLanguageIn) -> None:
    if body.default_language is None and body.allowed_languages is None:
        raise errors.ValidationError(
            "Nothing to update: send default_language and/or allowed_languages",
            field_errors=[{"field": "body", "code": "required", "message": "nothing to update"}],
            code="required",
        )
