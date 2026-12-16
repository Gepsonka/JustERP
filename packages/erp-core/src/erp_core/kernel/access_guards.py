"""Kernel access and tenancy guards as write hooks (issue #360).

These rules used to be Postgres triggers. They are kernel write hooks now
(``module=None``), registered on the tables they guard, so they hold on every
path that writes through :mod:`erp_core.data.writes`: the API, the CLI, the
platform API, the worker and :func:`~erp_core.data.raw_write`.
:mod:`erp_core.tables` imports this module, so every writer of a guarded table
has them in place. Services may run the same check earlier for a friendlier
error; the hook is the guarantee.

Guards (checks that raise, undoing the write through the layer's savepoint):

- **Tenant consistency.** A role grant (``core.user_role``), a role-profile
  bundle row (``core.role_profile_role``) and a profile assignment
  (``core.user_role_profile``, ``core.user_module_profile``) reference roles
  and profiles of their own tenant only; a document share
  (``core.doc_share``) names a recipient and a creator whose active tenant is
  the sharing tenant.
- **Administrators.** The ``Administrator`` role cannot be removed or
  renamed; the last grant of an administrator role (``Administrator`` or the
  legacy ``Tenant Admin``) cannot be removed or moved, and its last active
  holder cannot be deactivated. Deleting a role profile or a user, whose
  foreign keys cascade their grants, must leave an active holder too.
  These checks lock the tenant's administrator role rows (``FOR NO KEY
  UPDATE``, in id order) before they count, so two concurrent changes that
  each leave one administrator serialize, and the second one sees the first
  and fails.
- **Kernel.** ``core`` is the kernel, never a module: no
  ``meta.tenant_module`` row may name it.

Effects (after hooks that write, set-based, through the layer, so the guards
above run on what they write):

- a new tenant gets the standard roles ``Administrator`` and ``System
  Manager``;
- a new role grant gives the user a ``core.tenant_member`` row (history: rows
  are never deleted, deactivation flips ``is_active``);
- a changed role-profile bundle or profile assignment resyncs the derived
  grants (``core.user_role`` rows with ``granted_via_profile_id``): roles
  that left the bundle or the user go, new ones arrive; direct grants and
  other profiles' grants are never touched.

Rows that foreign-key cascades delete never pass through the write layer, so
the hooks above guard the deleted parent instead: a role profile and a user
(see above), the ``Administrator`` role (it cannot go at all). Deleting a
tenant stays unguarded: the whole tenant goes.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any, Final
from uuid import UUID

from erp_core import errors
from erp_core.data import (
    InRows,
    RowChange,
    TenantConnection,
    WriteEvent,
    after_write,
    before_write,
    delete_where,
    upsert_many,
)
from erp_core.kernel import KERNEL_NAME
from erp_core.tables import (
    DOC_SHARE,
    ROLE,
    ROLE_PROFILE,
    ROLE_PROFILE_ROLE,
    TENANT,
    TENANT_MEMBER,
    TENANT_MODULE,
    USER,
    USER_MODULE_PROFILE,
    USER_ROLE,
    USER_ROLE_PROFILE,
)

__all__ = [
    "ADMINISTRATOR_ROLE",
    "ADMIN_ROLE_NAMES",
    "STANDARD_ROLE_SEEDS",
    "LastAdministratorError",
    "sync_profile_grants",
]

#: The tenant owner role: never removed or renamed while its tenant exists.
ADMINISTRATOR_ROLE: Final = "Administrator"

#: Administrator roles: each keeps at least one grant and one active holder.
#: ``Tenant Admin`` is the legacy owner role fresh tenants still grant.
ADMIN_ROLE_NAMES: Final = ("Administrator", "Tenant Admin")

#: The standard roles every tenant is created with (name, description).
STANDARD_ROLE_SEEDS: Final = (
    (ADMINISTRATOR_ROLE, "Tenant owner: full access, cannot be removed"),
    ("System Manager", "May manage roles, permissions and users"),
)

#: The key of a role grant: a direct grant has no profile.
type GrantKey = tuple[UUID, UUID, UUID | None]


class LastAdministratorError(errors.ValidationError):
    """A change would leave the tenant without an administrator (HTTP 400)."""

    def __init__(self) -> None:
        super().__init__("The last administrator cannot be deactivated, removed or demoted")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _uuid(value: Any) -> UUID | None:
    """A UUID column value as :class:`UUID` (``None`` stays ``None``)."""
    return None if value is None else UUID(str(value))


def _stored(changes: Iterable[RowChange]) -> list[dict[str, Any]]:
    """The rows as stored by the write (after hooks): every ``new`` row."""
    return [change.new for change in changes if change.new is not None]


def _tenant(event: WriteEvent) -> UUID:
    """The tenant of an event on a tenant table (always set by the layer)."""
    if event.tenant_id is None:
        raise RuntimeError(f"{event.table} hooks need a tenant-scoped write")
    return event.tenant_id


async def _require_in_tenant(event: WriteEvent, *, column: str, label: str, sql: str) -> None:
    """Refuse stored rows whose ``column`` names a row of another tenant.

    ``sql`` selects the ``id`` of the referenced rows that belong to the
    tenant (``$1``) among the ids (``$2``). A missing row reads the same as
    another tenant's: the error never reveals which tenant holds the id.
    """
    wanted = {_uuid(row[column]) for row in _stored(event.changes)} - {None}
    if not wanted:
        return
    rows = await event.connection.fetch(sql, _tenant(event), sorted(wanted, key=str))
    missing = wanted - {UUID(str(row["id"])) for row in rows}
    if missing:
        first = min(missing, key=str)
        raise errors.ValidationError(
            f"{label} {first} is not a {label} of this tenant",
            field_errors=[{"field": column, "message": f"not a {label} of this tenant"}],
        )


async def _lock_admin_roles(connection: Any, tenant_id: UUID) -> dict[UUID, str]:
    """Lock the tenant's administrator role rows; return them by id.

    The row locks are the tenant's administrator mutex: every change that
    could remove the last administrator takes them (in id order) before it
    counts, then reads in a fresh statement, so it sees what a concurrent
    change committed meanwhile. ``FOR NO KEY UPDATE`` does not block the
    ``FOR KEY SHARE`` locks of foreign-key checks (new grants of the role).
    """
    rows = await connection.fetch(
        "SELECT id, name FROM core.role WHERE tenant_id = $1 AND name = ANY($2::text[])"
        " ORDER BY id FOR NO KEY UPDATE",
        tenant_id,
        list(ADMIN_ROLE_NAMES),
    )
    return {UUID(str(row["id"])): str(row["name"]) for row in rows}


# ---------------------------------------------------------------------------
# core.tenant: standard roles for every new tenant
# ---------------------------------------------------------------------------
@after_write(TENANT)
async def seed_standard_roles(event: WriteEvent) -> None:
    """Give every new tenant the standard roles (grants stay explicit)."""
    created = [
        UUID(str(change.new["id"])) for change in event.changes if change.old is None and change.new
    ]
    if not created:
        return
    # The new tenant is not the caller's tenant (a tenant connection, if any,
    # names another one): write on the plain connection, naming each tenant.
    connection = event.connection
    if isinstance(connection, TenantConnection):
        connection = connection.unscoped
    for tenant_id in created:
        await upsert_many(
            connection,
            ROLE,
            [{"name": name, "description": text} for name, text in STANDARD_ROLE_SEEDS],
            conflict=None,
            tenant_id=tenant_id,
        )


# ---------------------------------------------------------------------------
# core.role: the Administrator role stays
# ---------------------------------------------------------------------------
@after_write(ROLE)
async def protect_administrator_role(event: WriteEvent) -> None:
    """Refuse removing or renaming the ``Administrator`` role."""
    if event.op not in ("update", "delete", "upsert"):
        return
    for change in event.changes:
        if change.old is None or change.old["name"] != ADMINISTRATOR_ROLE:
            continue
        if change.new is None or change.new["name"] != ADMINISTRATOR_ROLE:
            raise errors.ValidationError(
                "The Administrator role cannot be removed or renamed",
                field_errors=[{"field": "role", "message": "the Administrator role is protected"}],
            )


# ---------------------------------------------------------------------------
# core.user_role: tenant consistency, last administrator grant, membership
# ---------------------------------------------------------------------------
def _grant_key(row: Mapping[str, Any]) -> GrantKey:
    return (
        UUID(str(row["user_id"])),
        UUID(str(row["role_id"])),
        _uuid(row.get("granted_via_profile_id")),
    )


@after_write(USER_ROLE)
async def check_user_role_tenant(event: WriteEvent) -> None:
    """Grant only this tenant's roles."""
    await _require_in_tenant(
        event,
        column="role_id",
        label="role",
        sql="SELECT id FROM core.role WHERE tenant_id = $1 AND id = ANY($2::uuid[])",
    )


_GRANT_COLUMNS: Final = ("user_id", "role_id", "granted_via_profile_id")


def _removed_grants(event: WriteEvent) -> set[GrantKey]:
    """The grants a write deletes or moves to another user, role or profile.

    Read before the statement, where every old row is known (an after
    event cannot pair an update that changes the key with its old row). A
    raw update shows no new values yet, and an assigned expression no plain
    value: both count as moving the grant.
    """
    removed: set[GrantKey] = set()
    for change in event.changes:
        old = change.old
        if old is None:
            continue
        if event.op == "upsert":
            after: Mapping[str, Any] | None = {**old, **event.assignments}
        else:
            after = change.new if event.op == "update" else None
        if after is None or any(after.get(column) != old.get(column) for column in _GRANT_COLUMNS):
            removed.add(_grant_key(old))
    return removed


@before_write(USER_ROLE)
async def protect_last_admin_grant(event: WriteEvent) -> None:
    """Never remove (or move away) the last grant of an administrator role."""
    removed = _removed_grants(event)
    if removed:
        await _require_admin_grants_left(event.connection, _tenant(event), removed)


async def _require_admin_grants_left(
    connection: Any, tenant_id: UUID, removed: set[GrantKey], *, active_only: bool = False
) -> None:
    """Every administrator role that lost a grant keeps another one.

    ``active_only`` counts only grants of active members (a missing
    membership row counts as active): a cascade that removes a holder's
    grants must leave an administrator who can still sign in.
    """
    admin_roles = await _lock_admin_roles(connection, tenant_id)
    touched = {role_id for _, role_id, _ in removed} & admin_roles.keys()
    if not touched:
        return
    rows = await connection.fetch(
        "SELECT ur.user_id, ur.role_id, ur.granted_via_profile_id,"
        " coalesce(m.is_active, true) AS is_active"
        " FROM core.user_role ur"
        " LEFT JOIN core.tenant_member m"
        "   ON m.tenant_id = ur.tenant_id AND m.user_id = ur.user_id"
        " WHERE ur.tenant_id = $1 AND ur.role_id = ANY($2::uuid[])",
        tenant_id,
        sorted(touched, key=str),
    )
    held = {
        UUID(str(row["role_id"]))
        for row in rows
        if _grant_key(row) not in removed and (row["is_active"] or not active_only)
    }
    if touched - held:
        raise LastAdministratorError


# ---------------------------------------------------------------------------
# Cascades into core.user_role: deleting a role profile or a user
# ---------------------------------------------------------------------------
@before_write(ROLE_PROFILE)
async def protect_admin_grants_of_profile(event: WriteEvent) -> None:
    """Refuse deleting a profile whose cascaded grants leave no active administrator."""
    profiles = {UUID(str(change.old["id"])) for change in event.changes if change.old is not None}
    if event.op != "delete" or not profiles:
        return
    tenant_id = _tenant(event)
    rows = await event.connection.fetch(
        "SELECT user_id, role_id, granted_via_profile_id FROM core.user_role"
        " WHERE tenant_id = $1 AND granted_via_profile_id = ANY($2::uuid[])",
        tenant_id,
        sorted(profiles, key=str),
    )
    if rows:
        await _require_admin_grants_left(
            event.connection, tenant_id, {_grant_key(row) for row in rows}, active_only=True
        )


@before_write(USER)
async def protect_admin_grants_of_user(event: WriteEvent) -> None:
    """Refuse deleting users whose cascaded grants leave a tenant without an active administrator.

    ``core.user`` is global: the grants of the deleted users are read in
    every tenant, then each tenant is checked under its own lock, in tenant
    id order.
    """
    users = {UUID(str(change.old["id"])) for change in event.changes if change.old is not None}
    if event.op != "delete" or not users:
        return
    connection = event.connection
    if isinstance(connection, TenantConnection):
        connection = connection.unscoped
    rows = await connection.fetch(
        "SELECT tenant_id, user_id, role_id, granted_via_profile_id FROM core.user_role"
        " WHERE user_id = ANY($1::uuid[])",
        sorted(users, key=str),
    )
    by_tenant: dict[UUID, set[GrantKey]] = {}
    for row in rows:
        by_tenant.setdefault(UUID(str(row["tenant_id"])), set()).add(_grant_key(row))
    for tenant_id in sorted(by_tenant, key=str):
        await _require_admin_grants_left(
            TenantConnection(connection, tenant_id),
            tenant_id,
            by_tenant[tenant_id],
            active_only=True,
        )


@after_write(USER_ROLE)
async def ensure_tenant_member(event: WriteEvent) -> None:
    """Give every newly granted user a membership row (history, never deleted)."""
    users = {
        UUID(str(change.new["user_id"]))
        for change in event.changes
        if change.old is None and change.new is not None
    }
    if users:
        await upsert_many(
            event.connection,
            TENANT_MEMBER,
            [{"user_id": user_id} for user_id in sorted(users, key=str)],
            conflict=("user_id",),
        )


# ---------------------------------------------------------------------------
# core.tenant_member: the last active administrator
# ---------------------------------------------------------------------------
@after_write(TENANT_MEMBER)
async def protect_last_active_administrator(event: WriteEvent) -> None:
    """Refuse deactivating the last active holder of an administrator role.

    A user without a membership row counts as active (rows predating the
    membership table), so writing an inactive row for one deactivates too.
    """
    deactivated = {
        UUID(str(change.new["user_id"]))
        for change in event.changes
        if change.new is not None
        and not change.new["is_active"]
        and (change.old is None or change.old["is_active"])
    }
    if not deactivated:
        return
    tenant_id = _tenant(event)
    admin_roles = await _lock_admin_roles(event.connection, tenant_id)
    if not admin_roles:
        return
    rows = await event.connection.fetch(
        "SELECT ur.user_id, ur.role_id, coalesce(m.is_active, true) AS is_active"
        " FROM core.user_role ur"
        " LEFT JOIN core.tenant_member m"
        "   ON m.tenant_id = ur.tenant_id AND m.user_id = ur.user_id"
        " WHERE ur.tenant_id = $1 AND ur.role_id = ANY($2::uuid[])",
        tenant_id,
        sorted(admin_roles, key=str),
    )
    lost = {UUID(str(row["role_id"])) for row in rows if UUID(str(row["user_id"])) in deactivated}
    kept = {
        UUID(str(row["role_id"]))
        for row in rows
        if row["is_active"] and UUID(str(row["user_id"])) not in deactivated
    }
    if lost - kept:
        raise LastAdministratorError


# ---------------------------------------------------------------------------
# Profiles: tenant consistency and derived grants
# ---------------------------------------------------------------------------
@after_write(ROLE_PROFILE_ROLE)
async def check_role_profile_role(event: WriteEvent) -> None:
    """Bundle only this tenant's roles into this tenant's profiles."""
    await _require_in_tenant(
        event,
        column="profile_id",
        label="role profile",
        sql="SELECT id FROM core.role_profile WHERE tenant_id = $1 AND id = ANY($2::uuid[])",
    )
    await _require_in_tenant(
        event,
        column="role_id",
        label="role",
        sql="SELECT id FROM core.role WHERE tenant_id = $1 AND id = ANY($2::uuid[])",
    )


@after_write(USER_ROLE_PROFILE)
async def check_user_role_profile(event: WriteEvent) -> None:
    """Assign only this tenant's role profiles."""
    await _require_in_tenant(
        event,
        column="profile_id",
        label="role profile",
        sql="SELECT id FROM core.role_profile WHERE tenant_id = $1 AND id = ANY($2::uuid[])",
    )


@after_write(USER_MODULE_PROFILE)
async def check_user_module_profile(event: WriteEvent) -> None:
    """Assign only this tenant's module profiles."""
    await _require_in_tenant(
        event,
        column="profile_id",
        label="module profile",
        sql="SELECT id FROM core.module_profile WHERE tenant_id = $1 AND id = ANY($2::uuid[])",
    )


def _changed_ids(changes: Iterable[RowChange], column: str) -> set[UUID]:
    """Every value of ``column`` before or after the write."""
    return {
        UUID(str(row[column]))
        for change in changes
        for row in (change.old, change.new)
        if row is not None and row[column] is not None
    }


@after_write(ROLE_PROFILE_ROLE)
async def sync_bundle_grants(event: WriteEvent) -> None:
    """A changed bundle resyncs the derived grants of every assigned user."""
    profiles = _changed_ids(event.changes, "profile_id")
    if profiles:
        await sync_profile_grants(event.connection, profiles=profiles)


@after_write(USER_ROLE_PROFILE)
async def sync_assignment_grants(event: WriteEvent) -> None:
    """A changed assignment resyncs that user's grants from that profile."""
    profiles = _changed_ids(event.changes, "profile_id")
    if profiles:
        await sync_profile_grants(
            event.connection, profiles=profiles, users=_changed_ids(event.changes, "user_id")
        )


async def sync_profile_grants(
    connection: TenantConnection, *, profiles: set[UUID], users: set[UUID] | None = None
) -> None:
    """Make the profile-derived grants of ``profiles`` match their assignments.

    For each assigned user, the grants derived from a profile are exactly the
    profile's bundle; derived grants of users no longer assigned go. ``users``
    narrows the resync to those users (an assignment change). Three reads,
    then at most one delete and one insert, through the write layer (so the
    grant guards above run on them). Direct grants and grants derived from
    other profiles are never touched.
    """
    tenant_id = connection.tenant_id
    profile_ids = sorted(profiles, key=str)
    user_ids = None if users is None else sorted(users, key=str)
    assigned = await connection.fetch(
        "SELECT user_id, profile_id FROM core.user_role_profile"
        " WHERE tenant_id = $1 AND profile_id = ANY($2::uuid[])"
        " AND ($3::uuid[] IS NULL OR user_id = ANY($3::uuid[]))",
        tenant_id,
        profile_ids,
        user_ids,
    )
    bundled = await connection.fetch(
        "SELECT profile_id, role_id FROM core.role_profile_role"
        " WHERE tenant_id = $1 AND profile_id = ANY($2::uuid[])",
        tenant_id,
        profile_ids,
    )
    derived = await connection.fetch(
        "SELECT user_id, role_id, granted_via_profile_id FROM core.user_role"
        " WHERE tenant_id = $1 AND granted_via_profile_id = ANY($2::uuid[])"
        " AND ($3::uuid[] IS NULL OR user_id = ANY($3::uuid[]))",
        tenant_id,
        profile_ids,
        user_ids,
    )
    roles_by_profile: dict[UUID, set[UUID]] = {}
    for row in bundled:
        roles_by_profile.setdefault(UUID(str(row["profile_id"])), set()).add(
            UUID(str(row["role_id"]))
        )
    wanted: set[GrantKey] = {
        (UUID(str(row["user_id"])), role_id, UUID(str(row["profile_id"])))
        for row in assigned
        for role_id in roles_by_profile.get(UUID(str(row["profile_id"])), ())
    }
    current = {_grant_key(row) for row in derived}
    stale = sorted(current - wanted, key=str)
    if stale:
        await delete_where(
            connection,
            USER_ROLE,
            {("user_id", "role_id", "granted_via_profile_id"): InRows(stale)},
        )
    missing = sorted(wanted - current, key=str)
    if missing:
        await upsert_many(
            connection,
            USER_ROLE,
            [
                {"user_id": user_id, "role_id": role_id, "granted_via_profile_id": profile_id}
                for user_id, role_id, profile_id in missing
            ],
            conflict=None,
        )


# ---------------------------------------------------------------------------
# core.doc_share: recipient and creator belong to the sharing tenant
# ---------------------------------------------------------------------------
@after_write(DOC_SHARE)
async def check_doc_share(event: WriteEvent) -> None:
    """Share only with (and as) users whose active tenant is this tenant."""
    tenant_id = _tenant(event)
    for column, role in (("shared_with_user_id", "recipient"), ("created_by", "creator")):
        # One lookup per distinct user: a batch of shares names few users.
        for user_id in sorted(
            {_uuid(row[column]) for row in _stored(event.changes)} - {None}, key=str
        ):
            member = await event.connection.fetchval(
                'SELECT 1 FROM core."user" WHERE id = $1 AND active_tenant_id = $2',
                user_id,
                tenant_id,
            )
            if member is None:
                raise errors.ValidationError(
                    f"doc_share {role} {user_id} is not a member of this tenant",
                    field_errors=[{"field": column, "message": "not a member of this tenant"}],
                )


# ---------------------------------------------------------------------------
# meta.tenant_module: the kernel is never a module row
# ---------------------------------------------------------------------------
@before_write(TENANT_MODULE)
async def refuse_kernel_module_row(event: WriteEvent) -> None:
    """Refuse writing a ``core`` row: the kernel cannot be enabled or disabled.

    Before the statement: inserted and upserted rows show as ``new``; a raw
    update shows only ``old`` (its new values are unknown yet), so a ``core``
    row on either side refuses. Deleting a stray ``core`` row stays allowed.
    """
    if event.op == "delete":
        return
    for change in event.changes:
        for row in (change.old, change.new):
            if row is not None and row.get("module") == KERNEL_NAME:
                raise errors.ValidationError(
                    f"module {KERNEL_NAME!r}: core is the kernel and is always present"
                    " (§9.11); it has no module state to enable or disable."
                )
