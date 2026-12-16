"""User management, invitations and self-service profile (issue #215).

Kernel user administration on the auth sidecar (``ARCHITECTURE.md`` §15.1):
Tenant Admins invite colleagues by email, list and edit members, and
deactivate/reactivate them; invitees accept through
``POST /api/v1/invitations/accept`` and land in the tenant with the invited
roles; every caller edits only their own profile.

Tenant scope always comes from the request context, never from a
parameter, so one tenant can never see or manage another's users, emails
or invitations. Invitations are authenticated by the invitee's verified
JWT email (no tenant claim needed: a brand-new user belongs to no tenant
yet), and the accept call only ever joins the caller to the invitation's
own tenant when the emails match.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import UTC, timedelta
from typing import Annotated, Any, Final
from uuid import UUID

import asyncpg
from erp_core import db, errors
from erp_core.auth import TokenVerificationError
from erp_core.data import (
    NOW,
    Excluded,
    NotIn,
    NowPlus,
    Table,
    TenantConnection,
    delete_where,
    insert,
    update,
    upsert,
    upsert_many,
)
from erp_core.deps import (
    CurrentContext,
    TransactionContext,
    bearer_scheme,
    get_verifier,
)
from erp_core.kernel.access_guards import lock_admin_roles
from erp_core.kernel.audit import audit_actor
from erp_core.tables import (
    CHANGE_LOG,
    TENANT_MEMBER,
    USER,
    USER_MODULE_PROFILE,
    USER_ROLE,
    USER_ROLE_PROFILE,
)
from fastapi import Depends, HTTPException, Query, status
from fastapi.routing import APIRouter
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, ConfigDict, Field

from erp_api.auth_admin import AuthUserExistsError, get_admin_client
from erp_api.i18n import fetch_tenant_language, validate_user_language
from erp_api.ratelimit import require_rate_limit

logger = logging.getLogger(__name__)

INVITATION = Table(
    "core.invitation",
    columns=(
        "email",
        "role_ids",
        "role_profile_id",
        "module_profile_id",
        "user_type",
        "status",
        "auth_user_id",
        "invited_by",
        "expires_at",
        "accepted_at",
        "revoked_at",
        "preexisting_auth_user",
    ),
)

router = APIRouter(prefix="/api/v1", tags=["users"], dependencies=[Depends(require_rate_limit)])

#: Invitation acceptance and lookup (no tenant claim required).
#:
#: The invitee often belongs to no tenant yet, so the generic rate limiter
#: (which keys on the verified tenant context) cannot run here. These two
#: routes need no tenant bucket: invitation ids are unguessable, acceptance
#: additionally requires the verified JWT email to match, and creation
#: itself is capped per tenant (``POST /users/invite``).
invitation_router = APIRouter(prefix="/api/v1", tags=["users"])

#: Roles allowed to manage other users. "Tenant Admin" is the legacy seed
#: role; "Administrator" and "System Manager" are the #92 standard roles.
_ADMIN_ROLES: Final = frozenset({"Tenant Admin", "Administrator", "System Manager"})

#: Per-tenant invitation creations per rolling hour (mail-cannon guard, §23).
_INVITE_CAP_PER_HOUR: Final = 20

_EMAIL_RE: Final = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_LANGUAGE_RE: Final = re.compile(r"^[A-Za-z]{2,3}([-_][A-Za-z0-9]{2,8})?$")
_TIME_ZONE_RE: Final = re.compile(r"^[A-Za-z0-9_+\-/]+$")
_USER_TYPES: Final = ("system", "portal")


def _require_admin(ctx: CurrentContext) -> None:
    if not set(ctx.roles) & _ADMIN_ROLES:
        raise errors.PermissionDenied("User management needs the Tenant Admin role")


async def _require_safe_invitations() -> None:
    """Refuse invitation work while Auth cannot prove email ownership.

    A verified JWT email proves the token signature, not that the address
    belongs to the holder: with open sign-up and email auto-confirm anyone
    can hold any address. Invitations only proceed when sign-up is disabled
    or auto-confirm is off; unreadable settings refuse as well (fail
    closed). Raises :class:`InvitationsUnsafeError` (409
    ``invitations_unsafe_auth_configuration``).
    """
    try:
        config = await get_admin_client().auth_config()
    except errors.IntegrationError as exc:
        raise errors.InvitationsUnsafeError(
            "Invitations are unavailable: the auth sidecar configuration could not"
            " be verified. Set AUTH_SIGNUP_ENABLED=false or"
            " AUTH_REQUIRE_EMAIL_VERIFICATION=true on the sidecar."
        ) from exc
    if not config.signup_enabled or config.email_verification_required:
        return
    raise errors.InvitationsUnsafeError(
        "Invitations are unavailable: the auth sidecar allows open sign-up without"
        " email verification (signup_enabled=true, email_verification_required=false)."
        " Set AUTH_SIGNUP_ENABLED=false or AUTH_REQUIRE_EMAIL_VERIFICATION=true on the"
        " sidecar."
    )


def normalize_email(raw: str) -> str:
    """Trim and lowercase an address; reject malformed values (§23)."""
    email = raw.strip().lower()
    if len(email) < 3 or len(email) > 320 or not _EMAIL_RE.match(email):
        raise errors.ValidationError(
            f"Invalid email address {raw.strip()!r}",
            field_errors=[{"field": "email", "message": "not a valid email address"}],
        )
    return email


def _reraise_membership_error(exc: BaseException) -> None:
    """Map integrity failures to safe 400s (no SQL leaks).

    The kernel guards (last administrator, tenant consistency) raise engine
    errors themselves (:mod:`erp_core.kernel.access_guards`), which pass
    through unchanged.
    """
    if isinstance(exc, asyncpg.UniqueViolationError):
        raise errors.ConflictError("A pending invitation for this address already exists") from exc
    if isinstance(
        exc,
        (
            asyncpg.CheckViolationError,
            asyncpg.ForeignKeyViolationError,
            asyncpg.NotNullViolationError,
            asyncpg.RaiseError,
        ),
    ):
        raise errors.ValidationError("Membership change rejected by the database") from exc
    if isinstance(exc, asyncpg.NoDataFoundError):
        raise errors.NotFound("Unknown invitation in this tenant") from exc
    if isinstance(exc, asyncpg.InsufficientPrivilegeError):
        if "not confirmed" in str(exc):
            raise errors.PermissionDenied("This account's email address is not confirmed") from exc
        raise errors.PermissionDenied(
            "This invitation was issued to a different email address"
        ) from exc


# ---------------------------------------------------------------------------
# Verified claims without a tenant (accept + pending invitations)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class VerifiedClaims:
    """Verified JWT identity for tenant-less calls (invite acceptance)."""

    user_id: str
    email: str


async def get_verified_claims(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
) -> VerifiedClaims:
    """Verify the bearer token without requiring a tenant claim.

    Invitees often belong to no tenant yet (their JWT carries no
    ``tenant_id``), so the tenant-scoped context cannot apply. The email
    claim is the acceptor's proof: acceptance only joins the caller when it
    matches the invitation address.
    """
    if (
        credentials is None
        or credentials.scheme.lower() != "bearer"
        or not credentials.credentials.strip()
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    try:
        claims = await get_verifier().verify_token(credentials.credentials.strip())
    except TokenVerificationError as exc:
        logger.info("rejected bearer token: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    subject = claims.get("sub")
    email = claims.get("email")
    if not isinstance(subject, str) or not subject:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if not isinstance(email, str) or not email.strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="The token carries no email address",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return VerifiedClaims(user_id=subject, email=email.strip().lower())


VerifiedContext = Annotated[VerifiedClaims, Depends(get_verified_claims)]


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------


class UserOut(BaseModel):
    """One tenant member (emails never cross the tenant boundary)."""

    model_config = ConfigDict(extra="forbid")

    id: UUID
    email: str | None = None
    display_name: str | None = None
    is_active: bool = True
    user_type: str = "system"
    roles: list[str] = Field(default_factory=list)
    role_ids: list[UUID] = Field(default_factory=list)
    role_profiles: list[str] = Field(default_factory=list)
    role_profile_ids: list[UUID] = Field(default_factory=list)
    module_profiles: list[str] = Field(default_factory=list)
    module_profile_ids: list[UUID] = Field(default_factory=list)
    last_sign_in_at: str | None = None
    member_since: str | None = None
    deactivated_at: str | None = None


class UserListOut(BaseModel):
    """Paginated member directory."""

    model_config = ConfigDict(extra="forbid")

    users: list[UserOut]
    total: int


class AssignablesOut(BaseModel):
    """Pickers for the invite dialog and the member editor."""

    model_config = ConfigDict(extra="forbid")

    roles: list[dict[str, Any]]
    role_profiles: list[dict[str, Any]]
    module_profiles: list[dict[str, Any]]


class UpdateUserIn(BaseModel):
    """Tenant Admin edit of a member (all fields optional)."""

    model_config = ConfigDict(extra="forbid")

    display_name: str | None = Field(default=None, max_length=200)
    user_type: str | None = None
    role_ids: list[UUID] | None = None
    role_profile_ids: list[UUID] | None = None
    module_profile_ids: list[UUID] | None = None


class InviteIn(BaseModel):
    """Invite a colleague: at least one role or a role profile."""

    model_config = ConfigDict(extra="forbid")

    email: str
    role_ids: list[UUID] = Field(default_factory=list)
    role_profile_id: UUID | None = None
    module_profile_id: UUID | None = None
    user_type: str = "system"


class InvitationOut(BaseModel):
    """One invitation (tokens are never stored, so none is ever exposed)."""

    model_config = ConfigDict(extra="forbid")

    id: UUID
    email: str
    status: str
    role_ids: list[UUID] = Field(default_factory=list)
    role_names: list[str] = Field(default_factory=list)
    role_profile_id: UUID | None = None
    role_profile_name: str | None = None
    module_profile_id: UUID | None = None
    module_profile_name: str | None = None
    user_type: str = "system"
    email_sent: bool = True
    expires_at: str | None = None
    created_at: str | None = None
    accepted_at: str | None = None


class InvitationListOut(BaseModel):
    """Tenant invitation list (no tokens: none is stored)."""

    model_config = ConfigDict(extra="forbid")

    invitations: list[InvitationOut]
    total: int


class AcceptIn(BaseModel):
    """Join the invitation's tenant (emails must match)."""

    model_config = ConfigDict(extra="forbid")

    invitation_id: UUID


class AcceptOut(BaseModel):
    """The joined tenant (the client then fetches a fresh access token)."""

    model_config = ConfigDict(extra="forbid")

    tenant_id: UUID


class PendingInvitationOut(BaseModel):
    """One invitation awaiting the caller's own address."""

    model_config = ConfigDict(extra="forbid")

    invitation_id: UUID
    tenant_id: UUID
    tenant_name: str
    tenant_slug: str
    roles: list[str] = Field(default_factory=list)
    role_profile_name: str | None = None
    user_type: str = "system"
    expires_at: str | None = None
    created_at: str | None = None


class SessionOut(BaseModel):
    """One active session (device facts the Admin API cannot provide)."""

    model_config = ConfigDict(extra="forbid")

    session_id: UUID
    created_at: str | None = None
    refreshed_at: str | None = None
    not_after: str | None = None
    ip: str | None = None
    user_agent: str | None = None


class SessionsOut(BaseModel):
    """A member's sessions plus their last sign-in."""

    model_config = ConfigDict(extra="forbid")

    user_id: UUID
    last_sign_in_at: str | None = None
    sessions: list[SessionOut] = Field(default_factory=list)


class SignOutOut(BaseModel):
    """How many sessions global sign-out revoked."""

    model_config = ConfigDict(extra="forbid")

    revoked: int


class ProfileOut(BaseModel):
    """The caller's own profile and per-user settings."""

    model_config = ConfigDict(extra="forbid")

    id: UUID
    email: str | None = None
    display_name: str | None = None
    user_type: str = "system"
    roles: list[str] = Field(default_factory=list)
    language: str | None = None
    time_zone: str | None = None
    default_company_id: UUID | None = None
    last_sign_in_at: str | None = None


class UpdateProfileIn(BaseModel):
    """Self-service profile edit (the caller's own membership only)."""

    model_config = ConfigDict(extra="forbid")

    display_name: str | None = Field(default=None, max_length=200)
    language: str | None = Field(default=None, max_length=16)
    time_zone: str | None = Field(default=None, max_length=64)
    default_company_id: UUID | None = None


# ---------------------------------------------------------------------------
# Directory helpers (engine transaction, tenant-scoped)
# ---------------------------------------------------------------------------


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


async def _directory(tx: TransactionContext) -> list[dict[str, Any]]:
    """Every membership in the caller's tenant (the helper filters by it)."""
    rows = await tx.connection.fetch("SELECT * FROM core.list_tenant_users($1)", tx.tenant_id)
    return [dict(row) for row in rows]


async def _direct_role_ids(tx: TransactionContext, *, tenant_id: UUID, user_id: UUID) -> list[UUID]:
    rows = await tx.connection.fetch(
        "SELECT role_id FROM core.user_role"
        " WHERE tenant_id = $1 AND user_id = $2 AND granted_via_profile_id IS NULL"
        " ORDER BY role_id",
        tenant_id,
        user_id,
    )
    return [UUID(str(row["role_id"])) for row in rows]


async def _profile_ids(
    tx: TransactionContext, *, table: str, tenant_id: UUID, user_id: UUID
) -> list[UUID]:
    rows = await tx.connection.fetch(
        f"SELECT profile_id FROM core.{table}"
        " WHERE tenant_id = $1 AND user_id = $2 ORDER BY profile_id",
        tenant_id,
        user_id,
    )
    return [UUID(str(row["profile_id"])) for row in rows]


def _user_out(
    row: dict[str, Any],
    *,
    role_ids: list[UUID] | None = None,
    role_profile_ids: list[UUID] | None = None,
    module_profile_ids: list[UUID] | None = None,
) -> UserOut:
    return UserOut(
        id=UUID(str(row["user_id"])),
        email=row["email"],
        display_name=row["display_name"],
        is_active=bool(row["is_active"]),
        user_type=str(row["user_type"]),
        roles=[str(name) for name in (row["roles"] or [])],
        role_ids=role_ids if role_ids is not None else [],
        role_profiles=[str(name) for name in (row["role_profiles"] or [])],
        role_profile_ids=role_profile_ids if role_profile_ids is not None else [],
        module_profiles=[str(name) for name in (row["module_profiles"] or [])],
        module_profile_ids=module_profile_ids if module_profile_ids is not None else [],
        last_sign_in_at=_iso(row["last_sign_in_at"]),
        member_since=_iso(row["member_since"]),
        deactivated_at=_iso(row["deactivated_at"]),
    )


async def _require_member(
    tx: TransactionContext, *, tenant_id: UUID, user_id: UUID
) -> dict[str, Any]:
    """Directory row for a member of the caller's tenant (404 otherwise)."""
    row = await tx.connection.fetchrow(
        "SELECT * FROM core.list_tenant_users($1) WHERE user_id = $2",
        tenant_id,
        user_id,
    )
    if row is None:
        raise errors.NotFound(f"Unknown user {user_id} in this tenant")
    return dict(row)


async def _audit(
    tx: TransactionContext,
    *,
    tenant_id: UUID,
    actor_id: UUID,
    entity: str,
    action: str,
    target_user_id: UUID,
    detail: dict[str, Any] | None = None,
) -> None:
    """Audit a membership action with no entity row of its own (§19)."""
    diff = {"target_user_id": str(target_user_id), **(detail or {})}
    await insert(
        tx.connection,
        CHANGE_LOG,
        {
            "entity": entity,
            "document_id": None,
            "action": action,
            "diff": json.dumps(diff),
            "actor": actor_id,
        },
        tenant_id=tenant_id,
    )


def _invitation_status(row: dict[str, Any]) -> str:
    """Stored status, with past-due pending rows read as expired."""
    status = str(row["status"])
    if status == "pending" and row["expires_at"] is not None:
        expires = row["expires_at"]
        from datetime import datetime

        moment = expires if isinstance(expires, str) else expires.isoformat()
        if moment < datetime.now(UTC).isoformat():
            return "expired"
    return status


async def _invitation_out(
    tx: TransactionContext, row: dict[str, Any], *, email_sent: bool = True
) -> InvitationOut:
    tenant_id = UUID(str(row["tenant_id"]))
    role_ids = [UUID(str(item)) for item in (row["role_ids"] or [])]
    role_names: list[str] = []
    if role_ids:
        names = await tx.connection.fetch(
            "SELECT name FROM core.role WHERE tenant_id = $1 AND id = ANY($2::uuid[])"
            " ORDER BY name",
            tenant_id,
            role_ids,
        )
        role_names = [str(item["name"]) for item in names]
    role_profile_name: str | None = None
    if row["role_profile_id"] is not None:
        role_profile_name = await tx.connection.fetchval(
            "SELECT name FROM core.role_profile WHERE tenant_id = $1 AND id = $2",
            tenant_id,
            UUID(str(row["role_profile_id"])),
        )
    module_profile_name: str | None = None
    if row["module_profile_id"] is not None:
        module_profile_name = await tx.connection.fetchval(
            "SELECT name FROM core.module_profile WHERE tenant_id = $1 AND id = $2",
            tenant_id,
            UUID(str(row["module_profile_id"])),
        )
    return InvitationOut(
        id=UUID(str(row["id"])),
        email=str(row["email"]),
        status=_invitation_status(row),
        role_ids=role_ids,
        role_names=role_names,
        role_profile_id=UUID(str(row["role_profile_id"])) if row["role_profile_id"] else None,
        role_profile_name=role_profile_name,
        module_profile_id=UUID(str(row["module_profile_id"])) if row["module_profile_id"] else None,
        module_profile_name=module_profile_name,
        user_type=str(row["user_type"]),
        email_sent=email_sent,
        expires_at=_iso(row["expires_at"]),
        created_at=_iso(row["created_at"]),
        accepted_at=_iso(row.get("accepted_at")),
    )


async def _invitation_auth_user(tx: TransactionContext, auth_user_id: UUID | None) -> UUID | None:
    """The ``core.user`` id for an invitation, if the row exists yet.

    Brand-new invitees have an identity user but no ``core.user`` row (it is
    created at accept), and the invitation FK points at ``core.user`` — so
    only link the id once the row exists.
    """
    if auth_user_id is None:
        return None
    exists = await tx.connection.fetchval('SELECT id FROM core."user" WHERE id = $1', auth_user_id)
    return auth_user_id if exists is not None else None


async def _resolve_grants(
    tx: TransactionContext, *, tenant_id: UUID, body: InviteIn | UpdateUserIn
) -> tuple[list[UUID], UUID | None, UUID | None]:
    """Validate role/profile ids against the caller's tenant (404 on foreign)."""
    role_ids = list(body.role_ids or [])
    if role_ids:
        found = await tx.connection.fetch(
            "SELECT id FROM core.role WHERE tenant_id = $1 AND id = ANY($2::uuid[])",
            tenant_id,
            role_ids,
        )
        known = {UUID(str(item["id"])) for item in found}
        unknown = [str(item) for item in role_ids if item not in known]
        if unknown:
            raise errors.NotFound(f"Unknown role {unknown[0]} in this tenant")
    role_profile_id = getattr(body, "role_profile_id", None)
    if role_profile_id is not None:
        exists = await tx.connection.fetchval(
            "SELECT EXISTS (SELECT 1 FROM core.role_profile WHERE tenant_id = $1 AND id = $2)",
            tenant_id,
            role_profile_id,
        )
        if not exists:
            raise errors.NotFound(f"Unknown role profile {role_profile_id} in this tenant")
    module_profile_id = getattr(body, "module_profile_id", None)
    if module_profile_id is not None:
        exists = await tx.connection.fetchval(
            "SELECT EXISTS (SELECT 1 FROM core.module_profile WHERE tenant_id = $1 AND id = $2)",
            tenant_id,
            module_profile_id,
        )
        if not exists:
            raise errors.NotFound(f"Unknown module profile {module_profile_id} in this tenant")
    return role_ids, role_profile_id, module_profile_id


# ---------------------------------------------------------------------------
# Member directory
# ---------------------------------------------------------------------------


@router.get(
    "/users",
    response_model=UserListOut,
    summary="List the tenant's members",
    description=(
        "Tenant Admins only. Name, email, roles and profiles, last sign-in "
        "and status for every membership in the caller's tenant; supports "
        "search, status and type filters. Never returns another tenant's users."
    ),
    responses={
        200: {"description": "Member directory (email is tenant-scoped)."},
        403: {"description": "Caller is not a tenant admin."},
    },
)
async def list_users(
    ctx: CurrentContext,
    tx: TransactionContext,
    search: Annotated[str, Query(max_length=200)] = "",
    status_filter: Annotated[str, Query(alias="status", pattern="^(active|inactive|all)$")] = "all",
    user_type: Annotated[str | None, Query(pattern="^(system|portal)$")] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> UserListOut:
    """List the caller's tenant members with search and status filters."""
    _require_admin(ctx)
    needle = search.strip().lower()
    users = []
    for row in await _directory(tx):
        if needle and not (
            needle in str(row["email"] or "").lower()
            or needle in str(row["display_name"] or "").lower()
        ):
            continue
        if status_filter == "active" and not row["is_active"]:
            continue
        if status_filter == "inactive" and row["is_active"]:
            continue
        if user_type is not None and str(row["user_type"]) != user_type:
            continue
        users.append(_user_out(row))
    return UserListOut(users=users[offset : offset + limit], total=len(users))


@router.get(
    "/users/assignables",
    response_model=AssignablesOut,
    summary="List assignable roles and profiles",
    description=(
        "Tenant Admins only. The roles, role profiles and module profiles "
        "the invite dialog and the member editor can assign."
    ),
    responses={
        200: {"description": "Tenant-scoped pickers."},
        403: {"description": "Caller is not a tenant admin."},
    },
)
async def list_assignables(ctx: CurrentContext, tx: TransactionContext) -> AssignablesOut:
    """List the roles and profiles available for assignment in this tenant."""
    _require_admin(ctx)
    tenant_id = UUID(ctx.tenant_id)
    roles = await tx.connection.fetch(
        "SELECT id, name FROM core.role WHERE tenant_id = $1 ORDER BY name", tenant_id
    )
    role_profiles = await tx.connection.fetch(
        "SELECT id, name FROM core.role_profile WHERE tenant_id = $1 ORDER BY name", tenant_id
    )
    module_profiles = await tx.connection.fetch(
        "SELECT id, name FROM core.module_profile WHERE tenant_id = $1 ORDER BY name", tenant_id
    )
    return AssignablesOut(
        roles=[{"id": str(item["id"]), "name": item["name"]} for item in roles],
        role_profiles=[{"id": str(item["id"]), "name": item["name"]} for item in role_profiles],
        module_profiles=[{"id": str(item["id"]), "name": item["name"]} for item in module_profiles],
    )


@router.get(
    "/users/{user_id}",
    response_model=UserOut,
    summary="Show one member",
    description="Tenant Admins only. Detail for one membership in the caller's tenant.",
    responses={
        200: {"description": "The member."},
        403: {"description": "Caller is not a tenant admin."},
        404: {"description": "Unknown user in this tenant."},
    },
)
async def get_user(user_id: UUID, ctx: CurrentContext, tx: TransactionContext) -> UserOut:
    """Show one member of the caller's tenant."""
    _require_admin(ctx)
    row = await _require_member(tx, tenant_id=UUID(ctx.tenant_id), user_id=user_id)
    return _user_out(
        row,
        role_ids=await _direct_role_ids(tx, tenant_id=UUID(ctx.tenant_id), user_id=user_id),
        role_profile_ids=await _profile_ids(
            tx, table="user_role_profile", tenant_id=UUID(ctx.tenant_id), user_id=user_id
        ),
        module_profile_ids=await _profile_ids(
            tx, table="user_module_profile", tenant_id=UUID(ctx.tenant_id), user_id=user_id
        ),
    )


@router.patch(
    "/users/{user_id}",
    response_model=UserOut,
    summary="Edit a member",
    description=(
        "Tenant Admins only. Display name, user type, direct roles and profile "
        "assignments. Demoting the last administrator fails with 400."
    ),
    responses={
        200: {"description": "The updated member."},
        400: {"description": "Last-administrator demotion or invalid value."},
        403: {"description": "Caller is not a tenant admin."},
        404: {"description": "Unknown user in this tenant."},
    },
)
async def update_user(
    user_id: UUID, body: UpdateUserIn, ctx: CurrentContext, tx: TransactionContext
) -> UserOut:
    """Edit a member's name, type, roles and profiles."""
    _require_admin(ctx)
    tenant_id = UUID(ctx.tenant_id)
    await _require_member(tx, tenant_id=tenant_id, user_id=user_id)
    if body.user_type is not None and body.user_type not in _USER_TYPES:
        raise errors.ValidationError(
            f"Unknown user type {body.user_type!r}",
            field_errors=[{"field": "user_type", "message": "must be system or portal"}],
        )
    # The administrator lock first, before any row lock (no deadlock with a
    # concurrent membership change; see erp_core.kernel.access_guards).
    await lock_admin_roles(tx.connection, tenant_id)
    try:
        if body.display_name is not None:
            await update(
                tx.connection, USER, user_id, {"display_name": body.display_name.strip() or None}
            )
        if body.user_type is not None:
            await update(tx.connection, TENANT_MEMBER, user_id, {"user_type": body.user_type})
        if body.role_ids is not None:
            wanted = set(body.role_ids)
            known = await tx.connection.fetch(
                "SELECT id FROM core.role WHERE tenant_id = $1 AND id = ANY($2::uuid[])",
                tenant_id,
                list(wanted),
            )
            known_ids = {UUID(str(item["id"])) for item in known}
            unknown = sorted(str(item) for item in wanted - known_ids)
            if unknown:
                raise errors.NotFound(f"Unknown role {unknown[0]} in this tenant")
            await delete_where(
                tx.connection,
                USER_ROLE,
                {"user_id": user_id, "granted_via_profile_id": None, "role_id": NotIn(wanted)},
            )
            # Direct grants are unique through the partial index
            # uq_user_role_direct (tenant_id, user_id, role_id) WHERE
            # granted_via_profile_id IS NULL: one upsert names it by its
            # predicate, so a concurrent grant of the same role is a no-op.
            await upsert_many(
                tx.connection,
                USER_ROLE,
                [{"user_id": user_id, "role_id": role_id} for role_id in sorted(wanted)],
                conflict=["user_id", "role_id"],
                conflict_where={"granted_via_profile_id": None},
                update=None,
            )
        if body.role_profile_ids is not None:
            await _replace_profiles(
                tx,
                tenant_id=tenant_id,
                user_id=user_id,
                profile_ids=body.role_profile_ids,
                kind="role",
            )
        if body.module_profile_ids is not None:
            await _replace_profiles(
                tx,
                tenant_id=tenant_id,
                user_id=user_id,
                profile_ids=body.module_profile_ids,
                kind="module",
            )
    except (errors.NotFound, errors.ValidationError):
        raise
    except BaseException as exc:
        _reraise_membership_error(exc)
        raise
    await _audit(
        tx,
        tenant_id=tenant_id,
        actor_id=UUID(ctx.user_id),
        entity="core.tenant_member",
        action="update",
        target_user_id=user_id,
    )
    return await get_user(user_id, ctx, tx)


async def _replace_profiles(
    tx: TransactionContext,
    *,
    tenant_id: UUID,
    user_id: UUID,
    profile_ids: list[UUID],
    kind: str,
) -> None:
    """Replace one user's profile assignments (the kernel sync hook follows)."""
    profile_table = "role_profile" if kind == "role" else "module_profile"
    assignments = USER_ROLE_PROFILE if kind == "role" else USER_MODULE_PROFILE
    if profile_ids:
        found = await tx.connection.fetch(
            f"SELECT id FROM core.{profile_table} WHERE tenant_id = $1 AND id = ANY($2::uuid[])",
            tenant_id,
            list(profile_ids),
        )
        known = {UUID(str(item["id"])) for item in found}
        unknown = sorted(str(item) for item in set(profile_ids) - known)
        if unknown:
            raise errors.NotFound(f"Unknown {kind} profile {unknown[0]} in this tenant")
    wanted = set(profile_ids)
    await delete_where(
        tx.connection, assignments, {"user_id": user_id, "profile_id": NotIn(wanted)}
    )
    await upsert_many(
        tx.connection,
        assignments,
        [{"user_id": user_id, "profile_id": profile_id} for profile_id in sorted(wanted)],
        conflict=("user_id", "profile_id"),
    )


@router.delete(
    "/users/{user_id}",
    status_code=204,
    summary="Remove a membership",
    description=(
        "Tenant Admins only. Deletes the member's roles and profile "
        "assignments, marks the membership inactive (history is kept) and "
        "revokes sessions. Removing the last administrator fails with 400."
    ),
    responses={
        204: {"description": "Membership removed."},
        400: {"description": "Last-administrator removal."},
        403: {"description": "Caller is not a tenant admin."},
        404: {"description": "Unknown user in this tenant."},
    },
)
async def remove_user(user_id: UUID, ctx: CurrentContext, tx: TransactionContext) -> None:
    """Remove a member from the caller's tenant (history is kept)."""
    _require_admin(ctx)
    tenant_id = UUID(ctx.tenant_id)
    await _require_member(tx, tenant_id=tenant_id, user_id=user_id)
    if user_id == UUID(ctx.user_id):
        raise errors.ValidationError("You cannot remove your own membership")
    # The administrator lock first, before any row lock (no deadlock with a
    # concurrent membership change; see erp_core.kernel.access_guards).
    await lock_admin_roles(tx.connection, tenant_id)
    try:
        await delete_where(tx.connection, USER_ROLE_PROFILE, {"user_id": user_id})
        await delete_where(tx.connection, USER_MODULE_PROFILE, {"user_id": user_id})
        await delete_where(tx.connection, USER_ROLE, {"user_id": user_id})
        await _deactivate_membership(tx, user_id=user_id, actor_id=UUID(ctx.user_id))
        revoked = await tx.connection.fetchval("SELECT core.revoke_user_sessions($1)", user_id)
    except (errors.NotFound, errors.ValidationError):
        raise
    except BaseException as exc:
        _reraise_membership_error(exc)
        raise
    await _audit(
        tx,
        tenant_id=tenant_id,
        actor_id=UUID(ctx.user_id),
        entity="core.tenant_member",
        action="remove",
        target_user_id=user_id,
        detail={"revoked_sessions": int(revoked or 0)},
    )


# ---------------------------------------------------------------------------
# Activate / deactivate
# ---------------------------------------------------------------------------


async def _deactivate_membership(tx: TransactionContext, *, user_id: UUID, actor_id: UUID) -> None:
    """Mark a membership inactive, creating its state row when missing."""
    inactive = {"is_active": False, "deactivated_at": NOW, "deactivated_by": actor_id}
    await upsert(
        tx.connection,
        TENANT_MEMBER,
        {"user_id": user_id, **inactive},
        conflict=("user_id",),
        update=inactive,
    )


@router.post(
    "/users/{user_id}/deactivate",
    response_model=UserOut,
    summary="Deactivate a member",
    description=(
        "Tenant Admins only. The member's token stops working on the next "
        "request (per-request membership check), their sessions are "
        "revoked, and history is kept. Deactivating the last "
        "administrator fails with 400."
    ),
    responses={
        200: {"description": "The deactivated member."},
        400: {"description": "Last-administrator deactivation."},
        403: {"description": "Caller is not a tenant admin."},
        404: {"description": "Unknown user in this tenant."},
    },
)
async def deactivate_user(user_id: UUID, ctx: CurrentContext, tx: TransactionContext) -> UserOut:
    """Deactivate a member with immediate effect (reversible)."""
    _require_admin(ctx)
    tenant_id = UUID(ctx.tenant_id)
    await _require_member(tx, tenant_id=tenant_id, user_id=user_id)
    if user_id == UUID(ctx.user_id):
        raise errors.ValidationError("You cannot deactivate your own membership")
    # The administrator lock first, before any row lock (no deadlock with a
    # concurrent membership change; see erp_core.kernel.access_guards).
    await lock_admin_roles(tx.connection, tenant_id)
    try:
        # The kernel guard raises when the last administrator would go.
        # Upsert (not update): a membership row missing its state row
        # (owner-written grants without a membership row) lands inactive too.
        await _deactivate_membership(tx, user_id=user_id, actor_id=UUID(ctx.user_id))
        revoked = await tx.connection.fetchval("SELECT core.revoke_user_sessions($1)", user_id)
    except errors.ValidationError:
        raise
    except BaseException as exc:
        _reraise_membership_error(exc)
        raise
    await _audit(
        tx,
        tenant_id=tenant_id,
        actor_id=UUID(ctx.user_id),
        entity="core.tenant_member",
        action="deactivate",
        target_user_id=user_id,
        detail={"revoked_sessions": int(revoked or 0)},
    )
    return await get_user(user_id, ctx, tx)


@router.post(
    "/users/{user_id}/reactivate",
    response_model=UserOut,
    summary="Reactivate a member",
    description="Tenant Admins only. Restores a deactivated membership.",
    responses={
        200: {"description": "The reactivated member."},
        403: {"description": "Caller is not a tenant admin."},
        404: {"description": "Unknown user in this tenant."},
    },
)
async def reactivate_user(user_id: UUID, ctx: CurrentContext, tx: TransactionContext) -> UserOut:
    """Reactivate a deactivated member."""
    _require_admin(ctx)
    tenant_id = UUID(ctx.tenant_id)
    await _require_member(tx, tenant_id=tenant_id, user_id=user_id)
    try:
        await update(
            tx.connection,
            TENANT_MEMBER,
            user_id,
            {"is_active": True, "deactivated_at": None, "deactivated_by": None},
        )
    except BaseException as exc:
        _reraise_membership_error(exc)
        raise
    await _audit(
        tx,
        tenant_id=tenant_id,
        actor_id=UUID(ctx.user_id),
        entity="core.tenant_member",
        action="reactivate",
        target_user_id=user_id,
    )
    return await get_user(user_id, ctx, tx)


# ---------------------------------------------------------------------------
# Sessions and credentials
# ---------------------------------------------------------------------------


@router.get(
    "/users/{user_id}/sessions",
    response_model=SessionsOut,
    summary="List a member's sessions",
    description=(
        "Tenant Admins only. Active sessions with device facts (IP, user "
        "agent) plus the last sign-in. Per-session remote sign-out is not "
        "offered: use sign-out below for a global sign-out."
    ),
    responses={
        200: {"description": "Sessions and last sign-in."},
        403: {"description": "Caller is not a tenant admin."},
        404: {"description": "Unknown user in this tenant."},
    },
)
async def list_sessions(user_id: UUID, ctx: CurrentContext, tx: TransactionContext) -> SessionsOut:
    """List a member's active sessions and last sign-in."""
    _require_admin(ctx)
    row = await _require_member(tx, tenant_id=UUID(ctx.tenant_id), user_id=user_id)
    # Identity sessions are not tenant data (the user's membership was checked
    # above), so this read runs outside the tenant guard on purpose.
    sessions = await tx.connection.unscoped.fetch(
        "SELECT * FROM core.list_user_sessions($1)", user_id
    )
    return SessionsOut(
        user_id=user_id,
        last_sign_in_at=_iso(row["last_sign_in_at"]),
        sessions=[
            SessionOut(
                session_id=UUID(str(item["session_id"])),
                created_at=_iso(item["created_at"]),
                refreshed_at=_iso(item["refreshed_at"]),
                not_after=_iso(item["not_after"]),
                ip=str(item["ip"]) if item["ip"] is not None else None,
                user_agent=item["user_agent"],
            )
            for item in sessions
        ],
    )


@router.post(
    "/users/{user_id}/sign-out",
    response_model=SignOutOut,
    summary="Sign a member out everywhere",
    description=(
        "Tenant Admins only. Revokes the member's sessions (global "
        "sign-out), so no new access token can be minted from them; short "
        "access tokens are rejected by the per-request membership check."
    ),
    responses={
        200: {"description": "Count of revoked sessions."},
        403: {"description": "Caller is not a tenant admin."},
        404: {"description": "Unknown user in this tenant."},
    },
)
async def sign_out_user(user_id: UUID, ctx: CurrentContext, tx: TransactionContext) -> SignOutOut:
    """Sign a member out everywhere (every session)."""
    _require_admin(ctx)
    tenant_id = UUID(ctx.tenant_id)
    await _require_member(tx, tenant_id=tenant_id, user_id=user_id)
    revoked = await tx.connection.fetchval("SELECT core.revoke_user_sessions($1)", user_id)
    await _audit(
        tx,
        tenant_id=tenant_id,
        actor_id=UUID(ctx.user_id),
        entity="core.tenant_member",
        action="sign_out",
        target_user_id=user_id,
        detail={"revoked": int(revoked or 0)},
    )
    return SignOutOut(revoked=int(revoked or 0))


@router.post(
    "/users/{user_id}/force-password-reset",
    status_code=204,
    summary="Force a password reset",
    description=(
        "Tenant Admins only. Sends the member a password-recovery email "
        "through the auth sidecar (requires its SMTP relay)."
    ),
    responses={
        204: {"description": "Recovery email triggered."},
        403: {"description": "Caller is not a tenant admin."},
        404: {"description": "Unknown user in this tenant."},
    },
)
async def force_password_reset(user_id: UUID, ctx: CurrentContext, tx: TransactionContext) -> None:
    """Send a member the password-recovery email."""
    _require_admin(ctx)
    tenant_id = UUID(ctx.tenant_id)
    row = await _require_member(tx, tenant_id=tenant_id, user_id=user_id)
    if not row["email"]:
        raise errors.ValidationError("This member has no email address on record")
    await get_admin_client().send_recovery_email(str(user_id))
    await _audit(
        tx,
        tenant_id=tenant_id,
        actor_id=UUID(ctx.user_id),
        entity="core.tenant_member",
        action="force_password_reset",
        target_user_id=user_id,
    )


# ---------------------------------------------------------------------------
# Invitations
# ---------------------------------------------------------------------------


@router.post(
    "/users/invite",
    response_model=InvitationOut,
    status_code=201,
    summary="Invite a colleague by email",
    description=(
        "Tenant Admins only. Provisions (or reuses) the identity user, sends "
        "the invite email through the auth sidecar, and stores the tenant plus "
        "the initial roles or role profile. Re-inviting refreshes the pending "
        "row. Capped at 20 creations per tenant per hour (429 beyond)."
    ),
    responses={
        201: {"description": "The stored invitation (never a token)."},
        400: {"description": "Invalid email, grants, or user type."},
        403: {"description": "Caller is not a tenant admin."},
        409: {"description": "Auth allows open sign-up with auto-confirm."},
        429: {"description": "Invitation cap exceeded for this hour."},
    },
)
async def invite_user(body: InviteIn, ctx: CurrentContext, tx: TransactionContext) -> InvitationOut:
    """Invite a colleague to the caller's tenant."""
    _require_admin(ctx)
    await _require_safe_invitations()
    tenant_id = UUID(ctx.tenant_id)
    email = normalize_email(body.email)
    if body.user_type not in _USER_TYPES:
        raise errors.ValidationError(
            f"Unknown user type {body.user_type!r}",
            field_errors=[{"field": "user_type", "message": "must be system or portal"}],
        )
    role_ids, role_profile_id, module_profile_id = await _resolve_grants(
        tx, tenant_id=tenant_id, body=body
    )
    if not role_ids and role_profile_id is None:
        raise errors.ValidationError(
            "An invitation needs at least one role or a role profile",
            field_errors=[{"field": "role_ids", "message": "roles or a role profile required"}],
        )
    created_this_hour = await tx.connection.fetchval(
        "SELECT count(*) FROM core.invitation"
        " WHERE tenant_id = $1 AND created_at > now() - interval '1 hour'",
        tenant_id,
    )
    if int(created_this_hour or 0) >= _INVITE_CAP_PER_HOUR:
        raise HTTPException(
            status_code=429,
            detail="Invitation limit reached for this hour, try again later",
            headers={"Retry-After": "3600"},
        )
    client = get_admin_client()
    raw_auth_id = await tx.connection.fetchval("SELECT core.find_auth_user_id_by_email($1)", email)
    # Whether the address belonged to a registered account (one with a
    # password) at creation: acceptance then requires that account's email
    # to be confirmed. Set once here, so a re-invited account keeps its
    # original (safe) value. A passwordless identity user (invited before,
    # link revoked or unused) is not "registered": the sidecar mints it a
    # fresh link and it accepts like a new user.
    preexisting_auth_user = False
    email_sent = False
    try:
        invited_id = await client.invite_user(email)
    except AuthUserExistsError:
        # A registered account: no link, the existing-account path.
        invited_id = None
        preexisting_auth_user = True
        raw_auth_id = raw_auth_id or await tx.connection.fetchval(
            "SELECT core.find_auth_user_id_by_email($1)", email
        )
        if raw_auth_id is None:
            raise errors.ValidationError("This address was just registered; invite again") from None
    if invited_id is not None:
        raw_auth_id = UUID(invited_id)
        email_sent = True
    elif raw_auth_id is None:
        # No mailer (local stacks): provision without email, or resolve a
        # user registered in the meantime.
        try:
            raw_auth_id = UUID(await client.create_user(email))
        except AuthUserExistsError:
            raw_auth_id = await tx.connection.fetchval(
                "SELECT core.find_auth_user_id_by_email($1)", email
            )
            if raw_auth_id is None:
                raise errors.ValidationError(
                    "This address was just registered; invite again"
                ) from None
            # Registered by someone else in the meantime: treat as pre-existing.
            preexisting_auth_user = True
    # Only link the id once its core.user row exists (created at accept).
    auth_user_id = await _invitation_auth_user(tx, raw_auth_id)
    try:
        # One pending invitation per (tenant, email): the partial unique
        # index where status = 'pending'. Re-inviting refreshes that row.
        row = await upsert(
            tx.connection,
            INVITATION,
            {
                "email": email,
                "role_ids": list(role_ids),
                "role_profile_id": role_profile_id,
                "module_profile_id": module_profile_id,
                "user_type": body.user_type,
                "auth_user_id": auth_user_id,
                "invited_by": UUID(ctx.user_id),
                "preexisting_auth_user": preexisting_auth_user,
            },
            conflict=["email"],
            conflict_where={"status": "pending"},
            update={
                "role_ids": Excluded(),
                "role_profile_id": Excluded(),
                "module_profile_id": Excluded(),
                "user_type": Excluded(),
                "auth_user_id": Excluded(),
                "invited_by": Excluded(),
                "expires_at": NowPlus(timedelta(days=7)),
            },
        )
    except BaseException as exc:
        _reraise_membership_error(exc)
        raise
    if row is None:  # pragma: no cover - INSERT ... RETURNING always yields a row
        raise errors.IntegrationError("Invitation did not persist")
    invitation = await _invitation_out(tx, row, email_sent=email_sent)
    if email_sent is False:
        # Delivery failed (typically no SMTP locally): the invitation is
        # still pending and the accept page lists it by email.
        logger.info("invitation %s stored without delivery email", invitation.id)
    return invitation


@router.get(
    "/invitations",
    response_model=InvitationListOut,
    summary="List the tenant's invitations",
    description=(
        "Tenant Admins only. Outstanding and past invitations for the "
        "caller's tenant (never tokens: none is stored). Past-due pending "
        "rows read as expired."
    ),
    responses={
        200: {"description": "Tenant-scoped invitation list."},
        403: {"description": "Caller is not a tenant admin."},
    },
)
async def list_invitations(
    ctx: CurrentContext,
    tx: TransactionContext,
    status_filter: Annotated[
        str | None, Query(alias="status", pattern="^(pending|accepted|revoked|expired)$")
    ] = None,
) -> InvitationListOut:
    """List the caller's tenant invitations (no tokens, none stored)."""
    _require_admin(ctx)
    rows = await tx.connection.fetch(
        "SELECT * FROM core.invitation WHERE tenant_id = $1 ORDER BY created_at DESC",
        UUID(ctx.tenant_id),
    )
    invitations = []
    for raw in rows:
        invitation = await _invitation_out(tx, dict(raw))
        if status_filter is not None and invitation.status != status_filter:
            continue
        invitations.append(invitation)
    return InvitationListOut(invitations=invitations, total=len(invitations))


@router.post(
    "/invitations/{invitation_id}/resend",
    response_model=InvitationOut,
    summary="Resend an invitation",
    description=(
        "Tenant Admins only. Re-sends the invite email through the auth sidecar "
        "for a pending invitation (no-op delivery for already-provisioned "
        "addresses). Past-due invitations read as expired and fail with 400."
    ),
    responses={
        200: {"description": "The refreshed invitation."},
        400: {"description": "Not a pending invitation."},
        403: {"description": "Caller is not a tenant admin."},
        404: {"description": "Unknown invitation in this tenant."},
        409: {"description": "Auth allows open sign-up with auto-confirm."},
    },
)
async def resend_invitation(
    invitation_id: UUID, ctx: CurrentContext, tx: TransactionContext
) -> InvitationOut:
    """Resend a pending invitation's email."""
    _require_admin(ctx)
    await _require_safe_invitations()
    tenant_id = UUID(ctx.tenant_id)
    row = await tx.connection.fetchrow(
        "SELECT * FROM core.invitation WHERE tenant_id = $1 AND id = $2",
        tenant_id,
        invitation_id,
    )
    if row is None:
        raise errors.NotFound(f"Unknown invitation {invitation_id} in this tenant")
    invitation = await _invitation_out(tx, dict(row))
    if invitation.status != "pending":
        raise errors.ValidationError(f"A {invitation.status} invitation cannot be resent")
    email_sent = True
    auth_user_id = await _invitation_auth_user(
        tx,
        await tx.connection.fetchval(
            "SELECT core.find_auth_user_id_by_email($1)", invitation.email
        ),
    )
    if auth_user_id is None:
        # Not a member anywhere yet: the sidecar mails a fresh single-use link
        # to a new or passwordless invitee (any older link dies) and refuses
        # (409) a registered account, which keeps the existing-account path.
        try:
            invited_id = await get_admin_client().invite_user(invitation.email)
        except AuthUserExistsError:
            invited_id = None
        if invited_id is not None:
            # Linked only once its core.user row exists (created at accept).
            auth_user_id = await _invitation_auth_user(tx, UUID(invited_id))
        else:
            email_sent = False
    if auth_user_id is not None:
        row = await update(tx.connection, INVITATION, invitation_id, {"auth_user_id": auth_user_id})
        assert row is not None
    return await _invitation_out(tx, dict(row), email_sent=email_sent)


@router.post(
    "/invitations/{invitation_id}/revoke",
    response_model=InvitationOut,
    summary="Revoke an invitation",
    description=(
        "Tenant Admins only. A revoked invitation can never be accepted. Once "
        "no invitation for the address is pending in any tenant, the invitee's "
        "set-password link ends too (a later invitation mails a fresh one)."
    ),
    responses={
        200: {"description": "The revoked invitation."},
        400: {"description": "Not a pending invitation."},
        403: {"description": "Caller is not a tenant admin."},
        404: {"description": "Unknown invitation in this tenant."},
        500: {
            "description": (
                "The auth sidecar could not end the invitee's set-password link;"
                " the revocation is rolled back and can be retried."
            )
        },
    },
)
async def revoke_invitation(
    invitation_id: UUID, ctx: CurrentContext, tx: TransactionContext
) -> InvitationOut:
    """Revoke a pending invitation (accepted/revoked/expired fail with 400)."""
    _require_admin(ctx)
    tenant_id = UUID(ctx.tenant_id)
    try:
        row = await update(
            tx.connection,
            INVITATION,
            invitation_id,
            {"status": "revoked", "revoked_at": NOW},
            where={"status": "pending"},
        )
    except BaseException as exc:
        _reraise_membership_error(exc)
        raise
    if row is None:
        existing = await tx.connection.fetchrow(
            "SELECT * FROM core.invitation WHERE tenant_id = $1 AND id = $2",
            tenant_id,
            invitation_id,
        )
        if existing is None:
            raise errors.NotFound(f"Unknown invitation {invitation_id} in this tenant")
        raise errors.ValidationError(f"A {existing['status']!s} invitation cannot be revoked")
    await _revoke_invitation_link(tx, str(row["email"]))
    return await _invitation_out(tx, row)


async def _revoke_invitation_link(tx: TransactionContext, email: str) -> None:
    """End the invitee's set-password link once no invitation is pending.

    The sidecar mints one link per identity user, shared by every tenant
    that invited the address: it is revoked only when the last pending
    invitation (in any tenant) is gone. A sidecar failure raises, so the
    revocation rolls back and can be retried.
    """
    # Deliberately cross-tenant: the link lives while any tenant still has a
    # pending invitation for the address, so this count runs outside the
    # tenant guard and returns a number, never another tenant's rows.
    remaining = await tx.connection.unscoped.fetchval(
        "SELECT count(*) FROM core.my_pending_invitations($1)", email
    )
    if int(remaining or 0) > 0:
        return
    identity_id = await tx.connection.fetchval("SELECT core.find_auth_user_id_by_email($1)", email)
    if identity_id is None:
        return
    await get_admin_client().revoke_invitation(str(identity_id))


@invitation_router.get(
    "/invitations/pending",
    response_model=list[PendingInvitationOut],
    summary="List my pending invitations",
    description=(
        "Self-service: pending invitations for the caller's own email "
        "address, whatever tenant they currently belong to. Only rows "
        "matching the verified JWT email are ever returned."
    ),
    responses={
        200: {"description": "The caller's own pending invitations."},
        401: {"description": "Missing or invalid token."},
        409: {"description": "Auth allows open sign-up with auto-confirm."},
    },
)
async def my_pending_invitations(claims: VerifiedContext) -> list[PendingInvitationOut]:
    """List the caller's own pending invitations by verified email."""
    await _require_safe_invitations()
    pool = await db.get_pool()
    async with pool.acquire() as connection:
        rows = await connection.fetch("SELECT * FROM core.my_pending_invitations($1)", claims.email)
    return [
        PendingInvitationOut(
            invitation_id=UUID(str(row["invitation_id"])),
            tenant_id=UUID(str(row["tenant_id"])),
            tenant_name=str(row["tenant_name"]),
            tenant_slug=str(row["tenant_slug"]),
            roles=[str(name) for name in (row["roles"] or [])],
            role_profile_name=row["role_profile_name"],
            user_type=str(row["user_type"]),
            expires_at=_iso(row["expires_at"]),
            created_at=_iso(row["created_at"]),
        )
        for row in rows
    ]


@invitation_router.post(
    "/invitations/accept",
    response_model=AcceptOut,
    summary="Accept an invitation",
    description=(
        "Self-service: join the invitation's tenant with the invited roles. "
        "The verified JWT email must match the invitation address; an "
        "existing user invited to a second tenant just gains a membership. "
        "The client then fetches a fresh access token so the next token "
        "carries the new tenant."
    ),
    responses={
        200: {"description": "The joined tenant."},
        400: {"description": "Revoked, expired or already-accepted invitation."},
        403: {"description": "Invitation issued to a different email address, or unconfirmed."},
        404: {"description": "Unknown invitation."},
        409: {"description": "Auth allows open sign-up with auto-confirm."},
    },
)
async def accept_invitation(body: AcceptIn, claims: VerifiedContext) -> AcceptOut:
    """Accept an invitation by id (emails must match)."""
    await _require_safe_invitations()
    pool = await db.get_pool()
    try:
        user_id = UUID(claims.user_id)
        async with pool.acquire() as connection, connection.transaction():
            # Lock the invitation first: two acceptances of one invitation
            # serialize, and the second sees the first one's outcome.
            await connection.fetchval(
                "SELECT id FROM core.invitation WHERE id = $1 FOR UPDATE", body.invitation_id
            )
            tenant_id = await connection.fetchval(
                "SELECT core.check_invitation_acceptance($1::uuid, $2::uuid, $3)",
                body.invitation_id,
                user_id,
                claims.email,
            )
            # The audit actor (the accepter may not be a member of any tenant yet).
            with audit_actor(user_id):
                await _join_invited_tenant(
                    connection,
                    tenant_id=UUID(str(tenant_id)),
                    invitation_id=body.invitation_id,
                    user_id=user_id,
                )
    except (ValueError, asyncpg.DataError) as exc:
        raise errors.ValidationError("Invalid invitation or user id") from exc
    except errors.ValidationError:
        raise
    except BaseException as exc:
        _reraise_membership_error(exc)
        raise
    return AcceptOut(tenant_id=UUID(str(tenant_id)))


async def _join_invited_tenant(
    connection: asyncpg.Connection, *, tenant_id: UUID, invitation_id: UUID, user_id: UUID
) -> None:
    """Write an accepted invitation: user row, membership, grants, status.

    Runs after :func:`core.check_invitation_acceptance` passed, in the same
    transaction. Every write goes through the write layer, so the kernel
    write hooks run on it (issue #360): the role-profile assignment syncs
    its derived grants, and every grant passes the tenant check. Invited
    roles or profiles deleted meanwhile are skipped.
    """
    scoped = TenantConnection(connection, tenant_id)
    invitation = await scoped.fetchrow(
        "SELECT status, role_ids, role_profile_id, module_profile_id, user_type"
        " FROM core.invitation WHERE tenant_id = $1 AND id = $2",
        tenant_id,
        invitation_id,
    )
    if invitation is None or invitation["status"] == "accepted":
        return  # accepted by this caller before: nothing left to write.
    # One user row per auth account; a re-invited deactivated member is
    # reactivated by accepting.
    await upsert(
        connection,
        USER,
        {"id": user_id, "active_tenant_id": tenant_id},
        conflict=("id",),
        update=("active_tenant_id",),
    )
    membership = {
        "is_active": True,
        "user_type": invitation["user_type"],
        "deactivated_at": None,
        "deactivated_by": None,
    }
    await upsert(
        scoped,
        TENANT_MEMBER,
        {"user_id": user_id, **membership},
        conflict=("user_id",),
        update=membership,
    )
    roles = await scoped.fetch(
        "SELECT id FROM core.role WHERE tenant_id = $1 AND id = ANY($2::uuid[]) ORDER BY id",
        tenant_id,
        list(invitation["role_ids"] or []),
    )
    await upsert_many(
        scoped,
        USER_ROLE,
        [{"user_id": user_id, "role_id": row["id"]} for row in roles],
        conflict=["user_id", "role_id"],
        conflict_where={"granted_via_profile_id": None},
        update=None,
    )
    for column, assignments, sql in (
        (
            "role_profile_id",
            USER_ROLE_PROFILE,
            "SELECT id FROM core.role_profile WHERE tenant_id = $1 AND id = $2",
        ),
        (
            "module_profile_id",
            USER_MODULE_PROFILE,
            "SELECT id FROM core.module_profile WHERE tenant_id = $1 AND id = $2",
        ),
    ):
        profile_id = invitation[column]
        if profile_id is not None and await scoped.fetchval(sql, tenant_id, profile_id):
            await upsert(
                scoped,
                assignments,
                {"user_id": user_id, "profile_id": profile_id},
                conflict=("user_id", "profile_id"),
            )
    # The join must leave a usable membership: when every invited role was
    # deleted meanwhile, accepting would strand the user with no access, so
    # the invitation fails instead (rolling everything back) and an admin
    # can re-invite.
    granted = await scoped.fetchval(
        "SELECT 1 FROM core.user_role WHERE tenant_id = $1 AND user_id = $2 LIMIT 1",
        tenant_id,
        user_id,
    )
    if granted is None:
        raise errors.ValidationError("This invitation no longer grants any role in this tenant")
    await update(
        scoped,
        INVITATION,
        invitation_id,
        {"status": "accepted", "accepted_at": NOW, "auth_user_id": user_id},
    )


# ---------------------------------------------------------------------------
# Self-service profile
# ---------------------------------------------------------------------------


@router.get(
    "/profile",
    response_model=ProfileOut,
    summary="Show my profile",
    description="Self-service: the caller's own profile and per-user settings.",
    responses={
        200: {"description": "The caller's profile."},
        401: {"description": "Missing or invalid token."},
    },
)
async def get_profile(ctx: CurrentContext, tx: TransactionContext) -> ProfileOut:
    """Show the caller's own profile (never anyone else's)."""
    user_id = UUID(ctx.user_id)
    row = await _require_member(tx, tenant_id=UUID(ctx.tenant_id), user_id=user_id)
    settings = await tx.connection.fetchrow(
        "SELECT language, time_zone, default_company_id FROM core.tenant_member"
        " WHERE tenant_id = $1 AND user_id = $2",
        UUID(ctx.tenant_id),
        user_id,
    )
    return ProfileOut(
        id=user_id,
        email=row["email"],
        display_name=row["display_name"],
        user_type=str(row["user_type"]),
        roles=[str(name) for name in (row["roles"] or [])],
        language=settings["language"] if settings else None,
        time_zone=settings["time_zone"] if settings else None,
        default_company_id=UUID(str(settings["default_company_id"]))
        if settings and settings["default_company_id"] is not None
        else None,
        last_sign_in_at=_iso(row["last_sign_in_at"]),
    )


@router.patch(
    "/profile",
    response_model=ProfileOut,
    summary="Edit my profile",
    description=(
        "Self-service: display name, language, time zone and default "
        "company. Password and email changes go through the auth sidecar's "
        "own confirmation flows in the client."
    ),
    responses={
        200: {"description": "The updated profile."},
        400: {"description": "Invalid language or time zone."},
        401: {"description": "Missing or invalid token."},
        404: {"description": "Unknown default company."},
    },
)
async def update_profile(
    body: UpdateProfileIn, ctx: CurrentContext, tx: TransactionContext
) -> ProfileOut:
    """Edit the caller's own profile and per-user settings."""
    tenant_id = UUID(ctx.tenant_id)
    user_id = UUID(ctx.user_id)
    if body.language is not None and not _LANGUAGE_RE.match(body.language):
        raise errors.ValidationError(
            f"Invalid language {body.language!r}",
            field_errors=[
                {
                    "field": "language",
                    "code": "invalid",
                    "message": "expected a BCP-47 tag like en or de-AT",
                }
            ],
            code="invalid",
        )
    if body.language is not None:
        # The profile language is validated against the tenant's allowed
        # set (issue #254 §1): regional variants pass through their base
        # language (de-AT for de), pseudo-locales only when explicit.
        _, configured = await fetch_tenant_language(tx.connection, tenant_id=tenant_id)
        body = body.model_copy(
            update={"language": validate_user_language(body.language, configured)}
        )
    if body.time_zone is not None and not _TIME_ZONE_RE.match(body.time_zone):
        raise errors.ValidationError(
            f"Invalid time zone {body.time_zone!r}",
            field_errors=[
                {"field": "time_zone", "message": "expected an IANA name like Europe/Vienna"}
            ],
        )
    if body.default_company_id is not None:
        # The default company must be live in the caller's tenant (issue
        # #109): a stale or foreign id is a 404, never stored, so the
        # shell never resolves a dead company layer from it.
        live = await tx.connection.fetchval(
            "select 1 from core.company where tenant_id = $1 and id = $2 and deleted_at is null",
            tenant_id,
            body.default_company_id,
        )
        if live is None:
            raise errors.NotFound(f"Unknown company {body.default_company_id}")
    try:
        if body.display_name is not None:
            await update(
                tx.connection, USER, user_id, {"display_name": body.display_name.strip() or None}
            )
        # Only the settings sent are written; the others keep their value.
        settings = {
            key: getattr(body, key)
            for key in ("language", "time_zone", "default_company_id")
            if getattr(body, key) is not None
        }
        if settings:
            await upsert(
                tx.connection,
                TENANT_MEMBER,
                {"user_id": user_id, **settings},
                conflict=("user_id",),
                update=list(settings),
            )
    except BaseException as exc:
        _reraise_membership_error(exc)
        raise
    await _audit(
        tx,
        tenant_id=tenant_id,
        actor_id=user_id,
        entity="core.tenant_member",
        action="profile_update",
        target_user_id=user_id,
    )
    return await get_profile(ctx, tx)


@router.post(
    "/profile/sign-out-everywhere",
    status_code=204,
    summary="Sign out everywhere",
    description=(
        "Self-service: revokes all of the caller's sessions through the "
        "auth sidecar (global sign-out), then the client signs out locally."
    ),
    responses={
        204: {"description": "Every session revoked."},
        401: {"description": "Missing or invalid token."},
    },
)
async def sign_out_everywhere(ctx: CurrentContext) -> None:
    """Global sign-out for the caller (every session of their identity)."""
    await get_admin_client().revoke_sessions(ctx.user_id)
