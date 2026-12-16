"""Role and access management endpoints (issue #92, slice 2: admin UIs).

Slice 1 enforced roles, role/module profiles, User Permissions and
document shares in the engine but left management to direct database
writes; this module is the self-service layer over the same tables, so
the admin UI never touches SQL. Every route needs one of the admin roles
(``Tenant Admin`` legacy plus the #92 ``Administrator`` / ``System
Manager`` standards), is tenant-scoped by the engine, and is audited by
the existing ``audit.change_log`` triggers on each table (§19). Writes
take effect on the next request: role and profile rows are read
per-request by ``PermissionStore``, and permission-rule saves invalidate
the compiled-metadata cache like any other customization.

Routes (``/api/v1/access``):

- ``GET users`` — tenant members with their roles (user pickers).
- ``GET/POST roles``, ``PATCH/DELETE roles/{id}`` — tenant roles with
  member counts, the desk-access flag, and standard-role protection.
- ``GET/POST role-profiles`` (+ ``/{id}``, members) — named role
  bundles; assigning a user syncs their roles through the 0032 trigger.
- ``GET/POST module-profiles`` (+ ``/{id}``, members) — blocked-module
  bundles enforced by the engine grant gate and navigation.
- ``GET/POST user-permissions`` (+ ``/{id}``, ``/bulk``) — link-value
  restrictions compiled into record-rule filters by the query builder.
- ``GET matrix`` — one entity's roles x rights x permlevels with the
  module default beside the tenant override per cell.
- ``PUT/DELETE matrix/cells`` — save or reset one tenant
  ``permission_rule`` customization through the §8 ceiling
  (tighten-only): anything the module never granted is a 400 naming
  each right, and saving the module grant deletes the override row.
"""

from __future__ import annotations

import json
import re
from typing import Any, Final
from uuid import UUID

from erp_core import errors
from erp_core.deps import CurrentContext, TransactionContext
from erp_core.metadata.compiler import get_compiled_entity, invalidate_cached_entity
from erp_core.metadata.customizations import check_permission_ceiling
from erp_core.permissions import RIGHTS, _parse_tenant_permission_rule
from fastapi import Depends, Query
from fastapi.responses import JSONResponse, Response
from fastapi.routing import APIRouter
from pydantic import BaseModel, ConfigDict

from erp_api.ratelimit import require_rate_limit

router = APIRouter(
    prefix="/api/v1/access", tags=["access"], dependencies=[Depends(require_rate_limit)]
)

#: Roles allowed to manage access (legacy seed plus #92 standards).
ADMIN_ROLES: Final = frozenset({"Tenant Admin", "Administrator", "System Manager"})

#: Seeded/structural roles: marked in responses, never renamed or deleted
#: through the API. ``Tenant Admin`` is the legacy seed name still
#: referenced by module metadata; ``All``/``Guest`` arrive with user types.
STANDARD_ROLES: Final = frozenset(
    {"Administrator", "System Manager", "All", "Guest", "Tenant Admin"}
)

#: Module names accepted in a module profile's blocked list.
_MODULE_NAME: Final = re.compile(r"^[a-z][a-z0-9_]{1,63}$")

_PERMISSION_RULE_KIND: Final = "permission_rule"

# meta.permission boolean columns in RIGHTS order (matches PermissionStore).
_RIGHT_COLUMNS: Final = (
    ("read", "can_read"),
    ("write", "can_write"),
    ("create", "can_create"),
    ("delete", "can_delete"),
    ("submit", "can_submit"),
    ("cancel", "can_cancel"),
    ("amend", "can_amend"),
    ("email", "can_email"),
    ("report", "can_report"),
    ("import", "can_import"),
    ("export", "can_export"),
    ("print", "can_print"),
    ("share", "can_share"),
    ("set_user_permissions", "can_set_user_permissions"),
)


def _require_admin(ctx: CurrentContext) -> None:
    """Reject callers without an admin role (403 names the role, not rows)."""
    if not set(ctx.roles) & ADMIN_ROLES:
        raise errors.PermissionDenied("access management", "administer")


def _tenant_id(ctx: CurrentContext) -> UUID:
    return UUID(ctx.tenant_id)


def _clean_name(value: Any, *, field: str) -> str:
    name = value.strip() if isinstance(value, str) else ""
    if not name:
        raise errors.ValidationError(
            f"Invalid {field}: must not be blank",
            field_errors=[{"field": field, "message": "must not be blank"}],
        )
    if len(name) > 100:
        raise errors.ValidationError(
            f"Invalid {field}: must be at most 100 characters",
            field_errors=[{"field": field, "message": "must be at most 100 characters"}],
        )
    return name


async def _member_exists(tx: TransactionContext, tenant_id: UUID, user_id: UUID) -> bool:
    """True when the user belongs to the tenant (either membership signal).

    Slice 1 checks ``active_tenant_id``; multi-tenant members whose active
    tenant is elsewhere still hold ``user_role`` rows here, so either
    signal counts — both are tenant-scoped, never cross-tenant.
    """
    row = await tx.connection.fetchrow(
        'SELECT 1 FROM core."user" u WHERE u.id = $2'
        " AND (u.active_tenant_id = $1"
        " OR EXISTS (SELECT 1 FROM core.user_role ur"
        " WHERE ur.tenant_id = $1 AND ur.user_id = u.id))",
        tenant_id,
        user_id,
    )
    return row is not None


async def _admin_member_count(
    tx: TransactionContext, tenant_id: UUID, *, exclude_user_id: UUID | None = None
) -> int:
    """Members holding the Administrator role, optionally excluding one user."""
    if exclude_user_id is None:
        return int(
            await tx.connection.fetchval(
                "SELECT count(DISTINCT ur.user_id) FROM core.user_role ur"
                " JOIN core.role r ON r.id = ur.role_id AND r.tenant_id = ur.tenant_id"
                " WHERE ur.tenant_id = $1 AND r.name = 'Administrator'",
                tenant_id,
            )
            or 0
        )
    return int(
        await tx.connection.fetchval(
            "SELECT count(DISTINCT ur.user_id) FROM core.user_role ur"
            " JOIN core.role r ON r.id = ur.role_id AND r.tenant_id = ur.tenant_id"
            " WHERE ur.tenant_id = $1 AND r.name = 'Administrator' AND ur.user_id <> $2",
            tenant_id,
            exclude_user_id,
        )
        or 0
    )


async def _role_row(
    tx: TransactionContext, tenant_id: UUID, role_id: UUID
) -> dict[str, Any] | None:
    row = await tx.connection.fetchrow(
        "SELECT id, name, description, desk_access, created_at FROM core.role"
        " WHERE id = $1 AND tenant_id = $2",
        role_id,
        tenant_id,
    )
    return dict(row) if row is not None else None


def _role_out(row: dict[str, Any], member_count: int = 0) -> dict[str, Any]:
    name = str(row["name"])
    return {
        "id": str(row["id"]),
        "name": name,
        "description": row["description"],
        "desk_access": bool(row["desk_access"]),
        "standard": name in STANDARD_ROLES,
        "member_count": member_count,
        "created_at": str(row["created_at"]),
    }


class RoleCreate(BaseModel):
    """Create one custom tenant role. Standard names are reserved."""

    model_config = ConfigDict(extra="forbid")

    name: str
    description: str | None = None
    desk_access: bool = True


class RolePatch(BaseModel):
    """Rename a role (custom roles only), edit its blurb or desk access."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    description: str | None = None
    desk_access: bool | None = None


@router.get(
    "/users",
    responses={403: {"description": "Caller is not a tenant admin."}},
)
async def list_users(
    ctx: CurrentContext,
    tx: TransactionContext,
    q: str | None = Query(default=None, max_length=200),
    limit: int = Query(default=50, ge=1, le=100),
) -> JSONResponse:
    """Tenant members with their role names, for admin user pickers."""
    _require_admin(ctx)
    tenant_id = _tenant_id(ctx)
    needle = q.strip() if isinstance(q, str) and q.strip() else None
    rows = await tx.connection.fetch(
        "SELECT u.id AS id, u.display_name AS display_name,"
        " coalesce(array_agg(r.name) FILTER (WHERE r.name IS NOT NULL), '{}') AS roles"
        " FROM core.tenant_member m"
        ' JOIN core."user" u ON u.id = m.user_id'
        " LEFT JOIN core.user_role ur ON ur.tenant_id = m.tenant_id AND ur.user_id = u.id"
        " LEFT JOIN core.role r ON r.id = ur.role_id AND r.tenant_id = ur.tenant_id"
        " WHERE m.tenant_id = $1"
        # tenant_member rows outlive a removal (history): only current
        # members, who still hold a role here, are listed.
        " AND EXISTS (SELECT 1 FROM core.user_role x"
        " WHERE x.tenant_id = m.tenant_id AND x.user_id = m.user_id)"
        + (" AND u.display_name ILIKE $2" if needle else "")
        + " GROUP BY u.id, u.display_name"
        " ORDER BY u.display_name NULLS LAST, u.id LIMIT 101",
        *([tenant_id] + ([f"%{needle}%"] if needle else [])),
    )
    items = [
        {
            "id": str(row["id"]),
            "label": (
                row["display_name"].strip()[:200]
                if isinstance(row["display_name"], str) and row["display_name"].strip()
                else "Someone"
            ),
            "roles": sorted(str(name) for name in (row["roles"] or [])),
        }
        for row in rows[:limit]
    ]
    return JSONResponse(content={"items": items})


@router.get(
    "/roles",
    responses={403: {"description": "Caller is not a tenant admin."}},
)
async def list_roles(ctx: CurrentContext, tx: TransactionContext) -> JSONResponse:
    """Every tenant role with its member count and standard marking."""
    _require_admin(ctx)
    tenant_id = _tenant_id(ctx)
    rows = await tx.connection.fetch(
        "SELECT id, name, description, desk_access, created_at FROM core.role"
        " WHERE tenant_id = $1 ORDER BY name",
        tenant_id,
    )
    counts = {
        str(row["role_id"]): int(row["members"])
        for row in await tx.connection.fetch(
            "SELECT role_id, count(DISTINCT user_id) AS members"
            " FROM core.user_role WHERE tenant_id = $1 GROUP BY role_id",
            tenant_id,
        )
    }
    return JSONResponse(
        content=[_role_out(dict(row), counts.get(str(row["id"]), 0)) for row in rows]
    )


@router.post(
    "/roles",
    status_code=201,
    responses={
        400: {"description": "Blank, reserved, or duplicate name."},
        403: {"description": "Caller is not a tenant admin."},
    },
)
async def create_role(
    body: RoleCreate, ctx: CurrentContext, tx: TransactionContext
) -> JSONResponse:
    """Create one custom tenant role (standard names are reserved)."""
    _require_admin(ctx)
    name = _clean_name(body.name, field="name")
    if name in STANDARD_ROLES:
        raise errors.ValidationError(
            f"Role {name!r} is a standard role and cannot be created",
            field_errors=[{"field": "name", "message": "standard role names are reserved"}],
        )
    description = body.description.strip() if isinstance(body.description, str) else None
    try:
        row = await tx.connection.fetchrow(
            "INSERT INTO core.role (tenant_id, name, description, desk_access)"
            " VALUES ($1, $2, $3, $4)"
            " RETURNING id, name, description, desk_access, created_at",
            _tenant_id(ctx),
            name,
            description,
            body.desk_access,
        )
    except Exception as exc:
        if "uq_role_tenant_id_name" in str(exc):
            raise errors.ValidationError(
                f"Role {name!r} already exists in this tenant",
                field_errors=[{"field": "name", "message": "already exists"}],
            ) from exc
        raise
    assert row is not None
    return JSONResponse(status_code=201, content=_role_out(dict(row), 0))


@router.patch(
    "/roles/{role_id}",
    responses={
        400: {"description": "Standard role rename, or duplicate name."},
        403: {"description": "Caller is not a tenant admin."},
        404: {"description": "Unknown role."},
    },
)
async def update_role(
    role_id: UUID, body: RolePatch, ctx: CurrentContext, tx: TransactionContext
) -> JSONResponse:
    """Edit a role; standard roles keep their names (desk access editable)."""
    _require_admin(ctx)
    tenant_id = _tenant_id(ctx)
    row = await _role_row(tx, tenant_id, role_id)
    if row is None:
        raise errors.NotFound(f"Unknown role {role_id}")
    name = str(row["name"])
    if body.name is not None:
        cleaned = _clean_name(body.name, field="name")
        if name in STANDARD_ROLES:
            raise errors.ValidationError(
                f"Standard role {name!r} cannot be renamed",
                field_errors=[{"field": "name", "message": "standard roles keep their names"}],
            )
        if cleaned in STANDARD_ROLES:
            raise errors.ValidationError(
                f"Role {cleaned!r} is a standard role and cannot be created",
                field_errors=[{"field": "name", "message": "standard role names are reserved"}],
            )
        if cleaned != name:
            try:
                await tx.connection.execute(
                    "UPDATE core.role SET name = $1 WHERE id = $2 AND tenant_id = $3",
                    cleaned,
                    role_id,
                    tenant_id,
                )
            except Exception as exc:
                if "uq_role_tenant_id_name" in str(exc):
                    raise errors.ValidationError(
                        f"Role {cleaned!r} already exists in this tenant",
                        field_errors=[{"field": "name", "message": "already exists"}],
                    ) from exc
                raise
    if body.description is not None:
        await tx.connection.execute(
            "UPDATE core.role SET description = $1 WHERE id = $2 AND tenant_id = $3",
            body.description.strip() or None,
            role_id,
            tenant_id,
        )
    if body.desk_access is not None:
        await tx.connection.execute(
            "UPDATE core.role SET desk_access = $1 WHERE id = $2 AND tenant_id = $3",
            body.desk_access,
            role_id,
            tenant_id,
        )
    refreshed = await _role_row(tx, tenant_id, role_id)
    assert refreshed is not None
    members = int(
        await tx.connection.fetchval(
            "SELECT count(DISTINCT user_id) FROM core.user_role"
            " WHERE tenant_id = $1 AND role_id = $2",
            tenant_id,
            role_id,
        )
        or 0
    )
    return JSONResponse(content=_role_out(refreshed, members))


@router.delete(
    "/roles/{role_id}",
    status_code=204,
    responses={
        400: {"description": "Standard role, or the last Administrator grant."},
        403: {"description": "Caller is not a tenant admin."},
        404: {"description": "Unknown role."},
    },
)
async def delete_role(role_id: UUID, ctx: CurrentContext, tx: TransactionContext) -> Response:
    """Delete a custom role; standard roles and the last admin stay put."""
    _require_admin(ctx)
    tenant_id = _tenant_id(ctx)
    row = await _role_row(tx, tenant_id, role_id)
    if row is None:
        raise errors.NotFound(f"Unknown role {role_id}")
    name = str(row["name"])
    if name in STANDARD_ROLES:
        raise errors.ValidationError(
            f"Standard role {name!r} cannot be deleted",
            field_errors=[{"field": "role", "message": "standard roles are protected"}],
        )
    # The DB trigger is the backstop; the pre-check turns the race-free
    # common case into a 400 that names the guardrail (§Audit and safety).
    if name == "Administrator" and await _admin_member_count(tx, tenant_id) > 0:
        raise errors.ValidationError(
            f"Cannot remove the last Administrator grant (tenant {tenant_id})",
            field_errors=[{"field": "role", "message": "the last Administrator cannot go"}],
        )
    await tx.connection.execute(
        "DELETE FROM core.role WHERE id = $1 AND tenant_id = $2", role_id, tenant_id
    )
    return Response(status_code=204)


def _profile_out(row: dict[str, Any], roles: list[str], member_count: int) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "name": str(row["name"]),
        "description": row["description"],
        "roles": roles,
        "member_count": member_count,
    }


async def _profile_role_names(
    tx: TransactionContext, tenant_id: UUID, profile_id: UUID
) -> list[str]:
    rows = await tx.connection.fetch(
        "SELECT r.name AS name FROM core.role_profile_role rpr"
        " JOIN core.role r ON r.id = rpr.role_id AND r.tenant_id = rpr.tenant_id"
        " WHERE rpr.tenant_id = $1 AND rpr.profile_id = $2 ORDER BY r.name",
        tenant_id,
        profile_id,
    )
    return [str(row["name"]) for row in rows]


async def _resolve_role_ids(
    tx: TransactionContext, tenant_id: UUID, roles: list[str]
) -> list[UUID]:
    """Resolve role names or ids to ids, rejecting unknown or foreign roles."""
    cleaned: list[str] = []
    for entry in roles:
        text = entry.strip() if isinstance(entry, str) else ""
        if not text:
            raise errors.ValidationError(
                "Invalid roles: entries must not be blank",
                field_errors=[{"field": "roles", "message": "entries must not be blank"}],
            )
        cleaned.append(text)
    resolved: list[UUID] = []
    for entry in dict.fromkeys(cleaned):
        row = await tx.connection.fetchrow(
            "SELECT id FROM core.role WHERE tenant_id = $1 AND (id::text = $2 OR name = $2)",
            tenant_id,
            entry,
        )
        if row is None:
            raise errors.ValidationError(
                f"Unknown role {entry!r} in this tenant",
                field_errors=[{"field": "roles", "message": f"unknown role {entry!r}"}],
            )
        resolved.append(UUID(str(row["id"])))
    return resolved


class RoleProfileCreate(BaseModel):
    """Create a named bundle of roles (members assigned separately)."""

    model_config = ConfigDict(extra="forbid")

    name: str
    description: str | None = None
    roles: list[str] = []


class RoleProfilePatch(BaseModel):
    """Rename a profile, edit its blurb, or replace its role bundle."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    description: str | None = None
    roles: list[str] | None = None


async def _set_profile_roles(
    tx: TransactionContext, tenant_id: UUID, profile_id: UUID, role_ids: list[UUID]
) -> None:
    """Replace the bundle; the 0032 sync trigger reconciles every member."""
    await tx.connection.execute(
        "DELETE FROM core.role_profile_role WHERE tenant_id = $1 AND profile_id = $2",
        tenant_id,
        profile_id,
    )
    for role_id in role_ids:
        await tx.connection.execute(
            "INSERT INTO core.role_profile_role (tenant_id, profile_id, role_id)"
            " VALUES ($1, $2, $3)",
            tenant_id,
            profile_id,
            role_id,
        )


@router.get(
    "/role-profiles",
    responses={403: {"description": "Caller is not a tenant admin."}},
)
async def list_role_profiles(ctx: CurrentContext, tx: TransactionContext) -> JSONResponse:
    """Every role profile with its roles and assigned-user count."""
    _require_admin(ctx)
    tenant_id = _tenant_id(ctx)
    rows = await tx.connection.fetch(
        "SELECT id, name, description FROM core.role_profile WHERE tenant_id = $1 ORDER BY name",
        tenant_id,
    )
    counts = {
        str(row["profile_id"]): int(row["members"])
        for row in await tx.connection.fetch(
            "SELECT profile_id, count(*) AS members FROM core.user_role_profile"
            " WHERE tenant_id = $1 GROUP BY profile_id",
            tenant_id,
        )
    }
    items = []
    for row in rows:
        profile_id = UUID(str(row["id"]))
        items.append(
            _profile_out(
                dict(row),
                await _profile_role_names(tx, tenant_id, profile_id),
                counts.get(str(row["id"]), 0),
            )
        )
    return JSONResponse(content=items)


@router.post(
    "/role-profiles",
    status_code=201,
    responses={
        400: {"description": "Blank or duplicate name, or unknown role."},
        403: {"description": "Caller is not a tenant admin."},
    },
)
async def create_role_profile(
    body: RoleProfileCreate, ctx: CurrentContext, tx: TransactionContext
) -> JSONResponse:
    """Create a role profile; assign users through its members routes."""
    _require_admin(ctx)
    name = _clean_name(body.name, field="name")
    role_ids = await _resolve_role_ids(tx, _tenant_id(ctx), list(body.roles))
    try:
        row = await tx.connection.fetchrow(
            "INSERT INTO core.role_profile (tenant_id, name, description)"
            " VALUES ($1, $2, $3) RETURNING id, name, description",
            _tenant_id(ctx),
            name,
            body.description.strip() if isinstance(body.description, str) else None,
        )
    except Exception as exc:
        if "uq_role_profile_tenant_id_name" in str(exc):
            raise errors.ValidationError(
                f"Role profile {name!r} already exists in this tenant",
                field_errors=[{"field": "name", "message": "already exists"}],
            ) from exc
        raise
    assert row is not None
    profile_id = UUID(str(row["id"]))
    await _set_profile_roles(tx, _tenant_id(ctx), profile_id, role_ids)
    return JSONResponse(
        status_code=201,
        content=_profile_out(
            dict(row), await _profile_role_names(tx, _tenant_id(ctx), profile_id), 0
        ),
    )


async def _get_role_profile(
    tx: TransactionContext, tenant_id: UUID, profile_id: UUID
) -> dict[str, Any]:
    row = await tx.connection.fetchrow(
        "SELECT id, name, description FROM core.role_profile WHERE id = $1 AND tenant_id = $2",
        profile_id,
        tenant_id,
    )
    if row is None:
        raise errors.NotFound(f"Unknown role profile {profile_id}")
    return dict(row)


class MemberBody(BaseModel):
    """Assign one tenant member to a profile."""

    model_config = ConfigDict(extra="forbid")

    user_id: UUID


@router.get(
    "/role-profiles/{profile_id}",
    responses={
        403: {"description": "Caller is not a tenant admin."},
        404: {"description": "Unknown role profile."},
    },
)
async def get_role_profile(
    profile_id: UUID, ctx: CurrentContext, tx: TransactionContext
) -> JSONResponse:
    """One role profile with its roles and assigned members."""
    _require_admin(ctx)
    tenant_id = _tenant_id(ctx)
    row = await _get_role_profile(tx, tenant_id, profile_id)
    members = await tx.connection.fetch(
        "SELECT u.id AS id, u.display_name AS display_name FROM core.user_role_profile urp"
        ' JOIN core."user" u ON u.id = urp.user_id'
        " WHERE urp.tenant_id = $1 AND urp.profile_id = $2 ORDER BY u.display_name NULLS LAST",
        tenant_id,
        profile_id,
    )
    return JSONResponse(
        content={
            **_profile_out(
                row,
                await _profile_role_names(tx, tenant_id, profile_id),
                len(members),
            ),
            "members": [
                {
                    "id": str(item["id"]),
                    "label": (
                        item["display_name"].strip()[:200]
                        if isinstance(item["display_name"], str) and item["display_name"].strip()
                        else "Someone"
                    ),
                }
                for item in members
            ],
        }
    )


@router.patch(
    "/role-profiles/{profile_id}",
    responses={
        400: {"description": "Duplicate name or unknown role."},
        403: {"description": "Caller is not a tenant admin."},
        404: {"description": "Unknown role profile."},
    },
)
async def update_role_profile(
    profile_id: UUID, body: RoleProfilePatch, ctx: CurrentContext, tx: TransactionContext
) -> JSONResponse:
    """Rename a profile or replace its bundle (members re-sync on save)."""
    _require_admin(ctx)
    tenant_id = _tenant_id(ctx)
    row = await _get_role_profile(tx, tenant_id, profile_id)
    if body.name is not None:
        cleaned = _clean_name(body.name, field="name")
        if cleaned != str(row["name"]):
            try:
                await tx.connection.execute(
                    "UPDATE core.role_profile SET name = $1 WHERE id = $2 AND tenant_id = $3",
                    cleaned,
                    profile_id,
                    tenant_id,
                )
            except Exception as exc:
                if "uq_role_profile_tenant_id_name" in str(exc):
                    raise errors.ValidationError(
                        f"Role profile {cleaned!r} already exists in this tenant",
                        field_errors=[{"field": "name", "message": "already exists"}],
                    ) from exc
                raise
    if body.description is not None:
        await tx.connection.execute(
            "UPDATE core.role_profile SET description = $1 WHERE id = $2 AND tenant_id = $3",
            body.description.strip() or None,
            profile_id,
            tenant_id,
        )
    if body.roles is not None:
        await _set_profile_roles(
            tx, tenant_id, profile_id, await _resolve_role_ids(tx, tenant_id, list(body.roles))
        )
    refreshed = await _get_role_profile(tx, tenant_id, profile_id)
    members = int(
        await tx.connection.fetchval(
            "SELECT count(*) FROM core.user_role_profile WHERE tenant_id = $1 AND profile_id = $2",
            tenant_id,
            profile_id,
        )
        or 0
    )
    return JSONResponse(
        content=_profile_out(
            refreshed, await _profile_role_names(tx, tenant_id, profile_id), members
        )
    )


@router.delete(
    "/role-profiles/{profile_id}",
    status_code=204,
    responses={
        403: {"description": "Caller is not a tenant admin."},
        404: {"description": "Unknown role profile."},
    },
)
async def delete_role_profile(
    profile_id: UUID, ctx: CurrentContext, tx: TransactionContext
) -> Response:
    """Delete a profile; synced grants go with it, direct grants stay."""
    _require_admin(ctx)
    tenant_id = _tenant_id(ctx)
    await _get_role_profile(tx, tenant_id, profile_id)
    await tx.connection.execute(
        "DELETE FROM core.role_profile WHERE id = $1 AND tenant_id = $2", profile_id, tenant_id
    )
    return Response(status_code=204)


@router.post(
    "/role-profiles/{profile_id}/members",
    status_code=201,
    responses={
        400: {"description": "Unknown user, or already assigned."},
        403: {"description": "Caller is not a tenant admin."},
        404: {"description": "Unknown role profile."},
    },
)
async def assign_role_profile(
    profile_id: UUID, body: MemberBody, ctx: CurrentContext, tx: TransactionContext
) -> JSONResponse:
    """Assign one member; the sync trigger grants the bundle's roles."""
    _require_admin(ctx)
    tenant_id = _tenant_id(ctx)
    await _get_role_profile(tx, tenant_id, profile_id)
    if not await _member_exists(tx, tenant_id, body.user_id):
        raise errors.ValidationError(
            f"Unknown user {body.user_id} in this tenant",
            field_errors=[{"field": "user_id", "message": "not a member of this tenant"}],
        )
    try:
        await tx.connection.execute(
            "INSERT INTO core.user_role_profile (tenant_id, user_id, profile_id)"
            " VALUES ($1, $2, $3)",
            tenant_id,
            body.user_id,
            profile_id,
        )
    except Exception as exc:
        if "pk_user_role_profile" in str(exc):
            raise errors.ValidationError(
                "That user is already assigned to this profile",
                field_errors=[{"field": "user_id", "message": "already assigned"}],
            ) from exc
        raise
    return JSONResponse(status_code=201, content={"profile_id": str(profile_id)})


@router.delete(
    "/role-profiles/{profile_id}/members/{user_id}",
    status_code=204,
    responses={
        400: {"description": "Removing the last Administrator."},
        403: {"description": "Caller is not a tenant admin."},
        404: {"description": "Unknown role profile or assignment."},
    },
)
async def unassign_role_profile(
    profile_id: UUID, user_id: UUID, ctx: CurrentContext, tx: TransactionContext
) -> Response:
    """Unassign one member; profile-derived roles go, direct grants stay."""
    _require_admin(ctx)
    tenant_id = _tenant_id(ctx)
    await _get_role_profile(tx, tenant_id, profile_id)
    row = await tx.connection.fetchrow(
        "SELECT 1 FROM core.user_role_profile"
        " WHERE tenant_id = $1 AND profile_id = $2 AND user_id = $3",
        tenant_id,
        profile_id,
        user_id,
    )
    if row is None:
        raise errors.NotFound(f"User {user_id} is not assigned to profile {profile_id}")
    # Last-Administrator guardrail: the sync trigger would revoke the
    # derived grant below, so the check runs before the delete (the DB
    # trigger stays the race backstop).
    derived_admin = await tx.connection.fetchrow(
        "SELECT 1 FROM core.user_role ur JOIN core.role r ON r.id = ur.role_id"
        " AND r.tenant_id = ur.tenant_id"
        " WHERE ur.tenant_id = $1 AND ur.user_id = $2 AND r.name = 'Administrator'"
        " AND ur.granted_via_profile_id = $3",
        tenant_id,
        user_id,
        profile_id,
    )
    if (
        derived_admin is not None
        and await _admin_member_count(tx, tenant_id, exclude_user_id=user_id) == 0
    ):
        direct_admin = await tx.connection.fetchrow(
            "SELECT 1 FROM core.user_role ur JOIN core.role r ON r.id = ur.role_id"
            " AND r.tenant_id = ur.tenant_id"
            " WHERE ur.tenant_id = $1 AND ur.user_id = $2 AND r.name = 'Administrator'"
            " AND ur.granted_via_profile_id IS NULL",
            tenant_id,
            user_id,
        )
        if direct_admin is None:
            raise errors.ValidationError(
                "Cannot remove the last Administrator grant",
                field_errors=[{"field": "user_id", "message": "the last Administrator cannot go"}],
            )
    await tx.connection.execute(
        "DELETE FROM core.user_role_profile"
        " WHERE tenant_id = $1 AND profile_id = $2 AND user_id = $3",
        tenant_id,
        profile_id,
        user_id,
    )
    return Response(status_code=204)


class ModuleProfileCreate(BaseModel):
    """Create a blocked-modules bundle (members assigned separately)."""

    model_config = ConfigDict(extra="forbid")

    name: str
    description: str | None = None
    blocked_modules: list[str] = []


class ModuleProfilePatch(BaseModel):
    """Rename a profile, edit its blurb, or replace its blocked list."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    description: str | None = None
    blocked_modules: list[str] | None = None


def _clean_modules(value: Any) -> list[str]:
    if not isinstance(value, list):
        raise errors.ValidationError(
            "Invalid blocked_modules: must be a list of module names",
            field_errors=[{"field": "blocked_modules", "message": "must be a list"}],
        )
    cleaned: list[str] = []
    for entry in value:
        text = entry.strip() if isinstance(entry, str) else ""
        if not _MODULE_NAME.match(text):
            raise errors.ValidationError(
                f"Invalid module {entry!r}: lowercase letters, digits and underscore",
                field_errors=[{"field": "blocked_modules", "message": f"invalid module {entry!r}"}],
            )
        if text not in cleaned:
            cleaned.append(text)
    return cleaned


def _module_profile_out(row: dict[str, Any], member_count: int) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "name": str(row["name"]),
        "description": row["description"],
        "blocked_modules": sorted(str(item) for item in (row["blocked_modules"] or [])),
        "member_count": member_count,
    }


async def _get_module_profile(
    tx: TransactionContext, tenant_id: UUID, profile_id: UUID
) -> dict[str, Any]:
    row = await tx.connection.fetchrow(
        "SELECT id, name, description, blocked_modules FROM core.module_profile"
        " WHERE id = $1 AND tenant_id = $2",
        profile_id,
        tenant_id,
    )
    if row is None:
        raise errors.NotFound(f"Unknown module profile {profile_id}")
    return dict(row)


@router.get(
    "/module-profiles",
    responses={403: {"description": "Caller is not a tenant admin."}},
)
async def list_module_profiles(ctx: CurrentContext, tx: TransactionContext) -> JSONResponse:
    """Every module profile with its blocked modules and member count."""
    _require_admin(ctx)
    tenant_id = _tenant_id(ctx)
    rows = await tx.connection.fetch(
        "SELECT id, name, description, blocked_modules FROM core.module_profile"
        " WHERE tenant_id = $1 ORDER BY name",
        tenant_id,
    )
    counts = {
        str(row["profile_id"]): int(row["members"])
        for row in await tx.connection.fetch(
            "SELECT profile_id, count(*) AS members FROM core.user_module_profile"
            " WHERE tenant_id = $1 GROUP BY profile_id",
            tenant_id,
        )
    }
    return JSONResponse(
        content=[_module_profile_out(dict(row), counts.get(str(row["id"]), 0)) for row in rows]
    )


@router.post(
    "/module-profiles",
    status_code=201,
    responses={
        400: {"description": "Blank or duplicate name, or bad module name."},
        403: {"description": "Caller is not a tenant admin."},
    },
)
async def create_module_profile(
    body: ModuleProfileCreate, ctx: CurrentContext, tx: TransactionContext
) -> JSONResponse:
    """Create a blocked-modules bundle; assigning a user hides those modules."""
    _require_admin(ctx)
    name = _clean_name(body.name, field="name")
    try:
        row = await tx.connection.fetchrow(
            "INSERT INTO core.module_profile (tenant_id, name, description, blocked_modules)"
            " VALUES ($1, $2, $3, $4) RETURNING id, name, description, blocked_modules",
            _tenant_id(ctx),
            name,
            body.description.strip() if isinstance(body.description, str) else None,
            _clean_modules(body.blocked_modules),
        )
    except Exception as exc:
        if "uq_module_profile_tenant_id_name" in str(exc):
            raise errors.ValidationError(
                f"Module profile {name!r} already exists in this tenant",
                field_errors=[{"field": "name", "message": "already exists"}],
            ) from exc
        raise
    assert row is not None
    return JSONResponse(status_code=201, content=_module_profile_out(dict(row), 0))


@router.get(
    "/module-profiles/{profile_id}",
    responses={
        403: {"description": "Caller is not a tenant admin."},
        404: {"description": "Unknown module profile."},
    },
)
async def get_module_profile(
    profile_id: UUID, ctx: CurrentContext, tx: TransactionContext
) -> JSONResponse:
    """One module profile with its blocked modules and assigned members."""
    _require_admin(ctx)
    tenant_id = _tenant_id(ctx)
    row = await _get_module_profile(tx, tenant_id, profile_id)
    members = await tx.connection.fetch(
        "SELECT u.id AS id, u.display_name AS display_name FROM core.user_module_profile ump"
        ' JOIN core."user" u ON u.id = ump.user_id'
        " WHERE ump.tenant_id = $1 AND ump.profile_id = $2 ORDER BY u.display_name NULLS LAST",
        tenant_id,
        profile_id,
    )
    return JSONResponse(
        content={
            **_module_profile_out(row, len(members)),
            "members": [
                {
                    "id": str(item["id"]),
                    "label": (
                        item["display_name"].strip()[:200]
                        if isinstance(item["display_name"], str) and item["display_name"].strip()
                        else "Someone"
                    ),
                }
                for item in members
            ],
        }
    )


@router.patch(
    "/module-profiles/{profile_id}",
    responses={
        400: {"description": "Duplicate name or bad module name."},
        403: {"description": "Caller is not a tenant admin."},
        404: {"description": "Unknown module profile."},
    },
)
async def update_module_profile(
    profile_id: UUID, body: ModuleProfilePatch, ctx: CurrentContext, tx: TransactionContext
) -> JSONResponse:
    """Rename a profile or replace its blocked list (applies next request)."""
    _require_admin(ctx)
    tenant_id = _tenant_id(ctx)
    row = await _get_module_profile(tx, tenant_id, profile_id)
    if body.name is not None:
        cleaned = _clean_name(body.name, field="name")
        if cleaned != str(row["name"]):
            try:
                await tx.connection.execute(
                    "UPDATE core.module_profile SET name = $1 WHERE id = $2 AND tenant_id = $3",
                    cleaned,
                    profile_id,
                    tenant_id,
                )
            except Exception as exc:
                if "uq_module_profile_tenant_id_name" in str(exc):
                    raise errors.ValidationError(
                        f"Module profile {cleaned!r} already exists in this tenant",
                        field_errors=[{"field": "name", "message": "already exists"}],
                    ) from exc
                raise
    if body.description is not None:
        await tx.connection.execute(
            "UPDATE core.module_profile SET description = $1 WHERE id = $2 AND tenant_id = $3",
            body.description.strip() or None,
            profile_id,
            tenant_id,
        )
    if body.blocked_modules is not None:
        await tx.connection.execute(
            "UPDATE core.module_profile SET blocked_modules = $1 WHERE id = $2 AND tenant_id = $3",
            _clean_modules(body.blocked_modules),
            profile_id,
            tenant_id,
        )
    refreshed = await _get_module_profile(tx, tenant_id, profile_id)
    members = int(
        await tx.connection.fetchval(
            "SELECT count(*) FROM core.user_module_profile"
            " WHERE tenant_id = $1 AND profile_id = $2",
            tenant_id,
            profile_id,
        )
        or 0
    )
    return JSONResponse(content=_module_profile_out(refreshed, members))


@router.delete(
    "/module-profiles/{profile_id}",
    status_code=204,
    responses={
        403: {"description": "Caller is not a tenant admin."},
        404: {"description": "Unknown module profile."},
    },
)
async def delete_module_profile(
    profile_id: UUID, ctx: CurrentContext, tx: TransactionContext
) -> Response:
    """Delete a module profile; members keep their roles, blocks lift."""
    _require_admin(ctx)
    tenant_id = _tenant_id(ctx)
    await _get_module_profile(tx, tenant_id, profile_id)
    await tx.connection.execute(
        "DELETE FROM core.module_profile WHERE id = $1 AND tenant_id = $2", profile_id, tenant_id
    )
    return Response(status_code=204)


@router.post(
    "/module-profiles/{profile_id}/members",
    status_code=201,
    responses={
        400: {"description": "Unknown user, or already assigned."},
        403: {"description": "Caller is not a tenant admin."},
        404: {"description": "Unknown module profile."},
    },
)
async def assign_module_profile(
    profile_id: UUID, body: MemberBody, ctx: CurrentContext, tx: TransactionContext
) -> JSONResponse:
    """Assign one member; their next request enforces the blocked list."""
    _require_admin(ctx)
    tenant_id = _tenant_id(ctx)
    await _get_module_profile(tx, tenant_id, profile_id)
    if not await _member_exists(tx, tenant_id, body.user_id):
        raise errors.ValidationError(
            f"Unknown user {body.user_id} in this tenant",
            field_errors=[{"field": "user_id", "message": "not a member of this tenant"}],
        )
    try:
        await tx.connection.execute(
            "INSERT INTO core.user_module_profile (tenant_id, user_id, profile_id)"
            " VALUES ($1, $2, $3)",
            tenant_id,
            body.user_id,
            profile_id,
        )
    except Exception as exc:
        if "pk_user_module_profile" in str(exc):
            raise errors.ValidationError(
                "That user is already assigned to this profile",
                field_errors=[{"field": "user_id", "message": "already assigned"}],
            ) from exc
        raise
    return JSONResponse(status_code=201, content={"profile_id": str(profile_id)})


@router.delete(
    "/module-profiles/{profile_id}/members/{user_id}",
    status_code=204,
    responses={
        403: {"description": "Caller is not a tenant admin."},
        404: {"description": "Unknown module profile or assignment."},
    },
)
async def unassign_module_profile(
    profile_id: UUID, user_id: UUID, ctx: CurrentContext, tx: TransactionContext
) -> Response:
    """Unassign one member; blocked modules return on their next request."""
    _require_admin(ctx)
    tenant_id = _tenant_id(ctx)
    await _get_module_profile(tx, tenant_id, profile_id)
    row = await tx.connection.fetchrow(
        "SELECT 1 FROM core.user_module_profile"
        " WHERE tenant_id = $1 AND profile_id = $2 AND user_id = $3",
        tenant_id,
        profile_id,
        user_id,
    )
    if row is None:
        raise errors.NotFound(f"User {user_id} is not assigned to profile {profile_id}")
    await tx.connection.execute(
        "DELETE FROM core.user_module_profile"
        " WHERE tenant_id = $1 AND profile_id = $2 AND user_id = $3",
        tenant_id,
        profile_id,
        user_id,
    )
    return Response(status_code=204)


class UserPermissionCreate(BaseModel):
    """Restrict one user to specific records of a linked entity."""

    model_config = ConfigDict(extra="forbid")

    user_id: UUID
    entity_key: str
    value: UUID
    apply_to_all: bool = True
    entities: list[str] = []
    is_default: bool = False


class UserPermissionBulk(BaseModel):
    """Apply one restriction to many users (bulk assignment)."""

    model_config = ConfigDict(extra="forbid")

    user_ids: list[UUID]
    entity_key: str
    value: UUID
    apply_to_all: bool = True
    entities: list[str] = []
    is_default: bool = False


def _user_permission_out(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "user_id": str(row["user_id"]),
        "entity_key": str(row["entity_key"]),
        "value": str(row["value"]),
        "apply_to_all": bool(row["apply_to_all"]),
        "entities": sorted(str(item) for item in (row["entities"] or [])),
        "is_default": bool(row["is_default"]),
        "created_at": str(row["created_at"]),
    }


async def _check_user_permission_scope(
    tx: TransactionContext,
    tenant_id: UUID,
    *,
    entity_key: str,
    entities: list[str],
    apply_to_all: bool,
) -> list[str]:
    """Validate the restriction targets: known entity, known scope list."""
    if not entity_key or not entity_key.strip():
        raise errors.ValidationError(
            "Invalid entity_key: must not be blank",
            field_errors=[{"field": "entity_key", "message": "must not be blank"}],
        )
    try:
        await get_compiled_entity(tx, tenant_id=tenant_id, entity_key=entity_key)
    except errors.NotFound as exc:
        raise errors.NotFound(f"Unknown entity {entity_key!r}") from exc
    if apply_to_all:
        if entities:
            raise errors.ValidationError(
                "Invalid entities: must be empty when apply_to_all is true",
                field_errors=[{"field": "entities", "message": "must be empty"}],
            )
        return []
    if not entities:
        raise errors.ValidationError(
            "Invalid entities: name at least one entity when apply_to_all is false",
            field_errors=[{"field": "entities", "message": "must not be empty"}],
        )
    for scoped in dict.fromkeys(entities):
        try:
            await get_compiled_entity(tx, tenant_id=tenant_id, entity_key=scoped)
        except errors.NotFound as exc:
            raise errors.ValidationError(
                f"Unknown entity {scoped!r} in entities",
                field_errors=[{"field": "entities", "message": f"unknown entity {scoped!r}"}],
            ) from exc
    return sorted(set(entities))


async def _store_user_permission(
    tx: TransactionContext,
    tenant_id: UUID,
    created_by: UUID | None,
    *,
    user_id: UUID,
    entity_key: str,
    value: UUID,
    apply_to_all: bool,
    entities: list[str],
    is_default: bool,
) -> tuple[dict[str, Any], bool]:
    """Insert or update one restriction; a new default clears the old one."""
    if is_default:
        await tx.connection.execute(
            "UPDATE core.user_permission SET is_default = FALSE"
            " WHERE tenant_id = $1 AND user_id = $2 AND entity_key = $3",
            tenant_id,
            user_id,
            entity_key,
        )
    row = await tx.connection.fetchrow(
        "INSERT INTO core.user_permission"
        " (tenant_id, user_id, entity_key, value, apply_to_all, entities,"
        "  is_default, created_by)"
        " VALUES ($1, $2, $3, $4, $5, $6, $7, $8)"
        " ON CONFLICT (tenant_id, user_id, entity_key, value) DO UPDATE SET"
        " apply_to_all = $5, entities = $6, is_default = $7"
        " RETURNING id, user_id, entity_key, value, apply_to_all,"
        " entities, is_default, created_at,"
        " (xmax = 0) AS inserted",
        tenant_id,
        user_id,
        entity_key,
        value,
        apply_to_all,
        entities,
        is_default,
        created_by,
    )
    assert row is not None
    return dict(row), bool(row["inserted"])


@router.get(
    "/user-permissions",
    responses={403: {"description": "Caller is not a tenant admin."}},
)
async def list_user_permissions(
    ctx: CurrentContext,
    tx: TransactionContext,
    user_id: UUID | None = None,
) -> JSONResponse:
    """A member's User Permissions (or every member's when unfiltered)."""
    _require_admin(ctx)
    tenant_id = _tenant_id(ctx)
    if user_id is not None and not await _member_exists(tx, tenant_id, user_id):
        raise errors.ValidationError(
            f"Unknown user {user_id} in this tenant",
            field_errors=[{"field": "user_id", "message": "not a member of this tenant"}],
        )
    rows = await tx.connection.fetch(
        "SELECT id, user_id, entity_key, value, apply_to_all, entities,"
        " is_default, created_at FROM core.user_permission"
        " WHERE tenant_id = $1"
        + (" AND user_id = $2" if user_id is not None else "")
        + " ORDER BY entity_key, value",
        *([tenant_id] + ([user_id] if user_id is not None else [])),
    )
    return JSONResponse(content=[_user_permission_out(dict(row)) for row in rows])


@router.post(
    "/user-permissions",
    status_code=201,
    responses={
        400: {"description": "Unknown user, entity, or bad scope."},
        403: {"description": "Caller is not a tenant admin."},
        404: {"description": "Unknown entity."},
    },
)
async def create_user_permission(
    body: UserPermissionCreate, ctx: CurrentContext, tx: TransactionContext
) -> JSONResponse:
    """Restrict one user to one record; applies on their next request."""
    _require_admin(ctx)
    tenant_id = _tenant_id(ctx)
    if not await _member_exists(tx, tenant_id, body.user_id):
        raise errors.ValidationError(
            f"Unknown user {body.user_id} in this tenant",
            field_errors=[{"field": "user_id", "message": "not a member of this tenant"}],
        )
    entities = await _check_user_permission_scope(
        tx,
        tenant_id,
        entity_key=body.entity_key,
        entities=list(body.entities),
        apply_to_all=body.apply_to_all,
    )
    row, _inserted = await _store_user_permission(
        tx,
        tenant_id,
        UUID(ctx.user_id) if ctx.user_id else None,
        user_id=body.user_id,
        entity_key=body.entity_key,
        value=body.value,
        apply_to_all=body.apply_to_all,
        entities=entities,
        is_default=body.is_default,
    )
    return JSONResponse(status_code=201, content=_user_permission_out(row))


@router.post(
    "/user-permissions/bulk",
    responses={
        400: {"description": "Unknown user, entity, or bad scope."},
        403: {"description": "Caller is not a tenant admin."},
        404: {"description": "Unknown entity."},
    },
)
async def bulk_user_permissions(
    body: UserPermissionBulk, ctx: CurrentContext, tx: TransactionContext
) -> JSONResponse:
    """Apply one restriction to many users (at most 100 per call)."""
    _require_admin(ctx)
    if not body.user_ids:
        raise errors.ValidationError(
            "Invalid user_ids: name at least one user",
            field_errors=[{"field": "user_ids", "message": "must not be empty"}],
        )
    if len(body.user_ids) > 100:
        raise errors.ValidationError(
            "Invalid user_ids: at most 100 users per call",
            field_errors=[{"field": "user_ids", "message": "at most 100 users per call"}],
        )
    tenant_id = _tenant_id(ctx)
    entities = await _check_user_permission_scope(
        tx,
        tenant_id,
        entity_key=body.entity_key,
        entities=list(body.entities),
        apply_to_all=body.apply_to_all,
    )
    created = 0
    items = []
    for user_id in dict.fromkeys(body.user_ids):
        if not await _member_exists(tx, tenant_id, user_id):
            raise errors.ValidationError(
                f"Unknown user {user_id} in this tenant",
                field_errors=[{"field": "user_ids", "message": f"unknown user {user_id}"}],
            )
        row, inserted = await _store_user_permission(
            tx,
            tenant_id,
            UUID(ctx.user_id) if ctx.user_id else None,
            user_id=user_id,
            entity_key=body.entity_key,
            value=body.value,
            apply_to_all=body.apply_to_all,
            entities=entities,
            is_default=body.is_default,
        )
        created += 1 if inserted else 0
        items.append(_user_permission_out(row))
    return JSONResponse(content={"created": created, "updated": len(items) - created})


@router.delete(
    "/user-permissions/{permission_id}",
    status_code=204,
    responses={
        403: {"description": "Caller is not a tenant admin."},
        404: {"description": "Unknown User Permission."},
    },
)
async def delete_user_permission(
    permission_id: UUID, ctx: CurrentContext, tx: TransactionContext
) -> Response:
    """Lift one restriction; the member's next request sees every record."""
    _require_admin(ctx)
    tenant_id = _tenant_id(ctx)
    row = await tx.connection.fetchrow(
        "SELECT id FROM core.user_permission WHERE id = $1 AND tenant_id = $2",
        permission_id,
        tenant_id,
    )
    if row is None:
        raise errors.NotFound(f"Unknown User Permission {permission_id}")
    await tx.connection.execute(
        "DELETE FROM core.user_permission WHERE id = $1 AND tenant_id = $2",
        permission_id,
        tenant_id,
    )
    return Response(status_code=204)


def _rights_map(row: dict[str, Any]) -> dict[str, bool]:
    return {right: bool(row[column]) for right, column in _RIGHT_COLUMNS}


class MatrixCellSave(BaseModel):
    """Save one cell: the full 14-right grant for a role x level x owner."""

    model_config = ConfigDict(extra="forbid")

    entity: str
    role: str
    permlevel: int = 0
    if_owner: bool = False
    rights: dict[str, bool]


@router.get(
    "/matrix",
    responses={
        403: {"description": "Caller is not a tenant admin."},
        404: {"description": "Unknown entity."},
    },
)
async def get_matrix(
    ctx: CurrentContext, tx: TransactionContext, entity: str = Query(min_length=1)
) -> JSONResponse:
    """One entity's rights matrix: module default beside tenant override.

    Cells exist per tenant role x module (permlevel, if_owner) combo, plus
    override-only rows the module no longer grants (orphans). ``effective``
    is the override when present, else the module grant — the same
    intersection the engine enforces.
    """
    _require_admin(ctx)
    tenant_id = _tenant_id(ctx)
    try:
        await get_compiled_entity(tx, tenant_id=tenant_id, entity_key=entity)
    except errors.NotFound as exc:
        raise errors.NotFound(f"Unknown entity {entity!r}") from exc
    role_rows = await tx.connection.fetch(
        "SELECT id, name, description, desk_access, created_at FROM core.role"
        " WHERE tenant_id = $1 ORDER BY name",
        tenant_id,
    )
    module_rows = await tx.connection.fetch(
        "SELECT role, permlevel, if_owner,"
        " can_read, can_write, can_create, can_delete, can_submit, can_cancel,"
        " can_amend, can_email, can_report, can_import, can_export, can_print,"
        " can_share, can_set_user_permissions"
        " FROM meta.permission WHERE entity_key = $1 AND is_active",
        entity,
    )
    module_by_key: dict[tuple[str, int, bool], dict[str, bool]] = {}
    for record in module_rows:
        key = (str(record["role"]), int(record["permlevel"]), bool(record["if_owner"]))
        cell = module_by_key.setdefault(key, dict.fromkeys(dict(_RIGHT_COLUMNS), False))
        for right, column in _RIGHT_COLUMNS:
            cell[right] = cell[right] or bool(record[column])
    tenant_rows = await tx.connection.fetch(
        "SELECT payload FROM meta.customization WHERE tenant_id = $1 AND target = $2 AND kind = $3",
        tenant_id,
        entity,
        _PERMISSION_RULE_KIND,
    )
    tenant_by_key: dict[tuple[str, int, bool], dict[str, bool]] = {}
    for record in tenant_rows:
        payload = record["payload"]
        if isinstance(payload, str):
            payload = json.loads(payload)
        if not isinstance(payload, dict):
            continue
        rule = _parse_tenant_permission_rule(dict(payload), source="tenant customization")
        tenant_by_key[(rule.role, rule.permlevel, rule.if_owner)] = {
            right: right in rule.rights for right in RIGHTS
        }
    tenant_names = {str(row["name"]) for row in role_rows}
    keys = sorted(
        {key for key in module_by_key if key[0] in tenant_names}
        | {key for key in tenant_by_key if key[0] in tenant_names}
    )
    cells = []
    for role, permlevel, if_owner in keys:
        module = module_by_key.get((role, permlevel, if_owner))
        tenant = tenant_by_key.get((role, permlevel, if_owner))
        base = module if module is not None else dict.fromkeys(RIGHTS, False)
        if tenant is not None:
            effective = {
                right: bool(tenant.get(right, False)) and bool(base.get(right, False))
                for right in RIGHTS
            }
        else:
            effective = dict(base)
        cells.append(
            {
                "role": role,
                "permlevel": permlevel,
                "if_owner": if_owner,
                "module": module,
                "tenant": tenant,
                "effective": {right: bool(effective[right]) for right in RIGHTS},
            }
        )
    return JSONResponse(
        content={
            "entity": entity,
            "rights": list(RIGHTS),
            "roles": [_role_out(dict(row)) for row in role_rows],
            "cells": cells,
        }
    )


@router.put(
    "/matrix/cells",
    responses={
        400: {"description": "Unknown role, bad level, or above the ceiling."},
        403: {"description": "Caller is not a tenant admin."},
        404: {"description": "Unknown entity."},
    },
)
async def save_matrix_cell(
    body: MatrixCellSave, ctx: CurrentContext, tx: TransactionContext
) -> JSONResponse:
    """Save one cell as a tenant ``permission_rule`` (tighten-only).

    Rights the module never granted are a 400 naming each right (§8);
    saving exactly the module grant deletes the override row (reset).
    """
    _require_admin(ctx)
    tenant_id = _tenant_id(ctx)
    try:
        await get_compiled_entity(tx, tenant_id=tenant_id, entity_key=body.entity)
    except errors.NotFound as exc:
        raise errors.NotFound(f"Unknown entity {body.entity!r}") from exc
    if not isinstance(body.permlevel, int) or isinstance(body.permlevel, bool):
        raise errors.ValidationError(
            "Invalid permlevel: must be an integer",
            field_errors=[{"field": "permlevel", "message": "must be an integer"}],
        )
    if not 0 <= body.permlevel <= 9:
        raise errors.ValidationError(
            "Invalid permlevel: must be between 0 and 9",
            field_errors=[{"field": "permlevel", "message": "must be between 0 and 9"}],
        )
    role_row = await tx.connection.fetchrow(
        "SELECT id FROM core.role WHERE tenant_id = $1 AND name = $2", tenant_id, body.role
    )
    if role_row is None:
        raise errors.ValidationError(
            f"Unknown role {body.role!r} in this tenant",
            field_errors=[{"field": "role", "message": "unknown role"}],
        )
    missing = [right for right in RIGHTS if right not in body.rights]
    if missing:
        raise errors.ValidationError(
            f"Cell for {body.role!r} on {body.entity!r} misses rights: {sorted(missing)}",
            field_errors=[
                {"field": right, "message": "every right needs an explicit grant"}
                for right in sorted(missing)
            ],
        )
    unknown = sorted(set(body.rights) - set(RIGHTS))
    if unknown:
        raise errors.ValidationError(
            f"Unknown rights: {unknown}",
            field_errors=[
                {"field": right, "message": "not a permission right"} for right in unknown
            ],
        )
    module_row = await tx.connection.fetchrow(
        "SELECT can_read, can_write, can_create, can_delete, can_submit, can_cancel,"
        " can_amend, can_email, can_report, can_import, can_export, can_print,"
        " can_share, can_set_user_permissions"
        " FROM meta.permission WHERE entity_key = $1 AND role = $2"
        " AND permlevel = $3 AND if_owner = $4 AND is_active",
        body.entity,
        body.role,
        body.permlevel,
        body.if_owner,
    )
    granted = frozenset(
        right
        for right, column in _RIGHT_COLUMNS
        if module_row is not None and bool(module_row[column])
    )
    requested = frozenset(right for right in RIGHTS if body.rights[right])
    check_permission_ceiling(
        granted,
        requested,
        entity_key=body.entity,
        role=body.role,
        source=f"matrix cell {body.role!r} on {body.entity!r}",
    )
    payload = {
        "entity": body.entity,
        "role": body.role,
        "permlevel": body.permlevel,
        "if_owner": body.if_owner,
        **{right: bool(body.rights[right]) for right in RIGHTS},
    }
    # Validated through the shared parser so only well-formed rules persist.
    _parse_tenant_permission_rule(dict(payload), source="matrix cell")
    existing = await tx.connection.fetchrow(
        "SELECT id, payload FROM meta.customization"
        " WHERE tenant_id = $1 AND target = $2 AND kind = $3"
        " AND payload->>'role' = $4 AND (payload->>'permlevel')::int = $5"
        " AND (payload->>'if_owner')::boolean IS NOT DISTINCT FROM $6",
        tenant_id,
        body.entity,
        _PERMISSION_RULE_KIND,
        body.role,
        body.permlevel,
        body.if_owner,
    )
    if requested == granted:
        if existing is not None:
            await tx.connection.execute(
                "DELETE FROM meta.customization WHERE id = $1 AND tenant_id = $2",
                existing["id"],
                tenant_id,
            )
        invalidate_cached_entity(tenant_id=ctx.tenant_id, entity_key=body.entity)
        return JSONResponse(content={"reset": True, "entity": body.entity})
    stored = json.dumps(payload)
    if existing is None:
        await tx.connection.execute(
            "INSERT INTO meta.customization (tenant_id, target, kind, payload, created_by)"
            " VALUES ($1, $2, $3, $4::jsonb, $5)",
            tenant_id,
            body.entity,
            _PERMISSION_RULE_KIND,
            stored,
            UUID(ctx.user_id) if ctx.user_id else None,
        )
    else:
        await tx.connection.execute(
            "UPDATE meta.customization SET payload = $1::jsonb WHERE id = $2 AND tenant_id = $3",
            stored,
            existing["id"],
            tenant_id,
        )
    invalidate_cached_entity(tenant_id=ctx.tenant_id, entity_key=body.entity)
    return JSONResponse(content={"reset": False, "entity": body.entity})


@router.delete(
    "/matrix/cells",
    responses={
        403: {"description": "Caller is not a tenant admin."},
        404: {"description": "Unknown entity, or no tenant override."},
    },
)
async def reset_matrix_cell(
    ctx: CurrentContext,
    tx: TransactionContext,
    entity: str = Query(min_length=1),
    role: str = Query(min_length=1),
    permlevel: int = Query(ge=0, le=9),
    if_owner: bool = Query(default=False),
) -> JSONResponse:
    """Reset one cell to the module default (delete the override row)."""
    _require_admin(ctx)
    tenant_id = _tenant_id(ctx)
    try:
        await get_compiled_entity(tx, tenant_id=tenant_id, entity_key=entity)
    except errors.NotFound as exc:
        raise errors.NotFound(f"Unknown entity {entity!r}") from exc
    existing = await tx.connection.fetchrow(
        "SELECT id FROM meta.customization"
        " WHERE tenant_id = $1 AND target = $2 AND kind = $3"
        " AND payload->>'role' = $4 AND (payload->>'permlevel')::int = $5"
        " AND (payload->>'if_owner')::boolean IS NOT DISTINCT FROM $6",
        tenant_id,
        entity,
        _PERMISSION_RULE_KIND,
        role,
        permlevel,
        if_owner,
    )
    if existing is None:
        raise errors.NotFound(
            f"No tenant override for {role!r} on {entity!r}"
            f" (permlevel {permlevel}, if_owner={if_owner})"
        )
    await tx.connection.execute(
        "DELETE FROM meta.customization WHERE id = $1 AND tenant_id = $2",
        existing["id"],
        tenant_id,
    )
    invalidate_cached_entity(tenant_id=ctx.tenant_id, entity_key=entity)
    return JSONResponse(content={"reset": True, "entity": entity})
