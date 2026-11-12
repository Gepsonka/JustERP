"""Shared company-scope helpers for kernel metadata routes (issue #109).

Theme layers (``theme.py``) and brand assets (``branding.py``) both scope
rows per company inside a tenant: parse the path id, prove the company
is live in the caller's tenant (same 404 as unknown, never revealing
another tenant's companies), and attribute writes. One definition here
so the two routers cannot drift.
"""

from __future__ import annotations

from uuid import UUID

from erp_core import errors
from erp_core.deps import CurrentContext, TransactionContext
from erp_api.access import ADMIN_ROLES


def parse_company_id(company_id: str) -> UUID:
    """Company path ids: UUID or a 400 naming the field."""
    try:
        return UUID(company_id)
    except ValueError:
        raise errors.ValidationError(
            f"Unknown company {company_id!r}",
            field_errors=[{"field": "company_id", "message": "must be a UUID"}],
        ) from None


async def require_live_company(
    company_id: UUID, ctx: CurrentContext, tx: TransactionContext
) -> None:
    """404 unless the company is live in the caller's tenant."""
    exists = await tx.connection.fetchval(
        "select 1 from core.company"
        " where tenant_id = $1::uuid and id = $2 and deleted_at is null",
        ctx.tenant_id,
        company_id,
    )
    if exists is None:
        # Same 404 as another tenant's id: never reveal existence.
        raise errors.NotFound(f"Unknown company {company_id}")


def require_admin(ctx: CurrentContext, *, action: str) -> None:
    """Tenant Admin (or equivalent admin role) gate for kernel writes."""
    if not set(ctx.roles) & ADMIN_ROLES:
        raise errors.PermissionDenied(f"{action} need the Tenant Admin role")


def created_by(ctx: CurrentContext) -> UUID | None:
    """Audit actor for customization-style writes (service users have none)."""
    try:
        return UUID(ctx.user_id)
    except ValueError:
        return None
