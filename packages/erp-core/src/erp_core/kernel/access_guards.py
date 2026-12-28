"""Kernel access and tenancy guards as write hooks (issue #360).

These rules used to be Postgres triggers. They are kernel write hooks now
(``module=None``), registered on the tables they guard, so they hold on every
path that writes through :mod:`erp_core.data.writes`: the API, the CLI, the
platform API, the worker and :func:`~erp_core.data.raw_write`.
:func:`register_kernel_guards` registers them; the API, worker and CLI call it
at startup, and importing this module (which :mod:`erp_core.tables` does)
calls it too, so every writer of a guarded table has them in place. Services
may run the same check earlier for a friendlier error; the hook is the
guarantee.

Guards (checks that raise, undoing the write through the layer's savepoint):

- **Tenant consistency.** A role grant (``core.user_role``), a role-profile
  bundle row (``core.role_profile_role``) and a profile assignment
  (``core.user_role_profile``, ``core.user_module_profile``) reference roles
  and profiles of their own tenant only; a document share
  (``core.doc_share``) names a recipient and a creator whose active tenant is
  the sharing tenant.
- **Administrators.** The ``Administrator`` role cannot be removed or
  renamed; the last grant of an administrator role (``Administrator`` or the
  legacy ``Tenant Admin``) keeps an active holder: removing or moving a
  grant, deactivating a holder, and deleting a role profile or a user
  (whose foreign keys cascade their grants) are refused otherwise. One rule
  everywhere: a touched administrator role keeps a grant held by an active
  member. These checks lock the tenant's administrator role rows (``FOR NO KEY
  UPDATE``, in id order) before they count, so two concurrent changes that
  each leave one administrator serialize, and the second one sees the first
  and fails.
- **Service accounts.** A service account signs in as an identity user of its
  own (ADR 0014): one the sign-in service knows, that no person has. The other
  way round, nobody becomes a member with the identity of an account.
- **Kernel.** ``core`` is the kernel, never a module: no
  ``meta.tenant_module`` row may name it.

Effects (after hooks that write, set-based, through the layer, so the guards
above run on what they write):

- a new tenant gets the standard roles ``Administrator`` and ``System
  Manager``;
- a new role grant gives the user a ``core.tenant_member`` row (history: rows
  are never deleted, deactivation flips ``is_active``);
- a deleted user's stored answers (``core.idempotency_key``) go with the user;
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
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from typing import Any, Final
from uuid import UUID

import asyncpg

from erp_core import errors
from erp_core.data import (
    InRows,
    NotIn,
    RowChange,
    Table,
    TenantConnection,
    WriteEvent,
    WriteHook,
    delete_where,
    upsert_many,
    write_hooks,
)
from erp_core.data.write_hooks import WriteWhen
from erp_core.identity import get_identity_directory
from erp_core.kernel import KERNEL_NAME
from erp_core.tables import (
    DOC_SHARE,
    IDEMPOTENCY_KEY,
    ROLE,
    ROLE_PROFILE,
    ROLE_PROFILE_ROLE,
    SERVICE_ACCOUNT,
    TENANT,
    TENANT_ERASURES,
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
    "KERNEL_GUARDS",
    "STANDARD_ROLE_SEEDS",
    "LastAdministratorError",
    "lock_admin_roles",
    "register_kernel_guards",
    "set_profile_roles",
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

#: A connection the guards read on: plain (platform, CLI) or tenant-scoped.
type Connection = asyncpg.Connection | TenantConnection

#: The ids among ``$2`` of this tenant's (``$1``) roles and profiles.
_ROLES_IN_TENANT_SQL: Final = (
    "SELECT id FROM core.role WHERE tenant_id = $1 AND id = ANY($2::uuid[])"
)
_ROLE_PROFILES_IN_TENANT_SQL: Final = (
    "SELECT id FROM core.role_profile WHERE tenant_id = $1 AND id = ANY($2::uuid[])"
)
_MODULE_PROFILES_IN_TENANT_SQL: Final = (
    "SELECT id FROM core.module_profile WHERE tenant_id = $1 AND id = ANY($2::uuid[])"
)
#: The roles of one role profile (``$2``) of the tenant (``$1``).
_BUNDLE_ROLES_SQL: Final = (
    "SELECT role_id FROM core.role_profile_role WHERE tenant_id = $1 AND profile_id = $2"
)
#: Every grant of the tenant's (``$1``) administrator roles (``$2``) and
#: whether its holder is active (no membership row counts as active).
_ADMIN_HOLDERS_SQL: Final = (
    "SELECT ur.user_id, ur.role_id, ur.granted_via_profile_id,"
    " coalesce(m.is_active, true) AS is_active"
    " FROM core.user_role ur"
    " LEFT JOIN core.tenant_member m ON m.tenant_id = ur.tenant_id AND m.user_id = ur.user_id"
    " WHERE ur.tenant_id = $1 AND ur.role_id = ANY($2::uuid[])"
)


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


async def lock_admin_roles(connection: Connection, tenant_id: UUID) -> dict[UUID, str]:
    """Lock the tenant's administrator role rows; return them by id.

    The row locks are the tenant's administrator mutex: every change that
    could remove the last administrator takes them (in id order) before it
    counts, then reads in a fresh statement, so it sees what a concurrent
    change committed meanwhile. ``FOR NO KEY UPDATE`` does not block the
    ``FOR KEY SHARE`` locks of foreign-key checks (new grants of the role).

    Routes that change memberships or grants call it first, before any other
    row lock, so every such transaction takes the tenant's locks in the same
    order (administrator roles, then the rows it writes) and none deadlocks.
    A second call in the same transaction is a no-op wait.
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


async def start_counting_erasures(event: WriteEvent) -> None:
    """Give every new tenant its count of anonymizations (:mod:`erp_core.kernel.erasures`)."""
    connection = event.connection
    if isinstance(connection, TenantConnection):
        connection = connection.unscoped
    for change in event.changes:
        if change.old is None and change.new:
            await upsert_many(
                connection,
                TENANT_ERASURES,
                [{"erasures": 0}],
                conflict=None,
                tenant_id=UUID(str(change.new["id"])),
            )


# ---------------------------------------------------------------------------
# core.role: the Administrator role stays
# ---------------------------------------------------------------------------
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


async def check_user_role_tenant(event: WriteEvent) -> None:
    """Grant only this tenant's roles."""
    await _require_in_tenant(
        event,
        column="role_id",
        label="role",
        sql=_ROLES_IN_TENANT_SQL,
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


async def protect_last_admin_grant(event: WriteEvent) -> None:
    """Never remove (or move away) the last active holder's administrator grant."""
    removed = _removed_grants(event)
    if removed:
        await _require_active_admin_left(event.connection, _tenant(event), removed=removed)


@dataclass(frozen=True, slots=True)
class _Holder:
    """One grant of an administrator role and whether its holder is active."""

    key: GrantKey
    is_active: bool

    @property
    def user_id(self) -> UUID:
        return self.key[0]

    @property
    def role_id(self) -> UUID:
        return self.key[1]


async def _admin_holders(
    connection: Connection, tenant_id: UUID
) -> tuple[dict[UUID, str], list[_Holder]]:
    """Lock the tenant's administrator roles, then read every grant of them.

    A member without a ``core.tenant_member`` row counts as active.
    """
    roles = await lock_admin_roles(connection, tenant_id)
    if not roles:
        return roles, []
    rows = await connection.fetch(_ADMIN_HOLDERS_SQL, tenant_id, sorted(roles, key=str))
    return roles, [_Holder(_grant_key(row), bool(row["is_active"])) for row in rows]


async def _require_active_admin_left(
    connection: Connection,
    tenant_id: UUID,
    *,
    removed: AbstractSet[GrantKey] = frozenset(),
    deactivated: AbstractSet[UUID] = frozenset(),
) -> None:
    """Every administrator role a change touches keeps an active holder.

    The one rule of every administrator guard: a role touched by the change
    (one of its grants is ``removed``, or one of its holders is
    ``deactivated``) that had an active holder must keep a grant, outside
    the change, held by an active member. Raises
    :class:`LastAdministratorError` otherwise.
    """
    roles, holders = await _admin_holders(connection, tenant_id)
    touched = {role_id for _, role_id, _ in removed} | {
        holder.role_id for holder in holders if holder.user_id in deactivated
    }
    # Only roles that had an active holder before the change are held to the
    # rule: a role without one (every holder already deactivated) is not
    # made worse by losing another grant. Deactivated holders were active
    # before (the deactivation guard reads after its write).
    had_active = {
        holder.role_id for holder in holders if holder.is_active or holder.user_id in deactivated
    }
    touched &= roles.keys() & had_active
    if not touched:
        return
    kept = {
        holder.role_id
        for holder in holders
        if holder.is_active and holder.key not in removed and holder.user_id not in deactivated
    }
    if touched - kept:
        raise LastAdministratorError


# ---------------------------------------------------------------------------
# Cascades into core.user_role: deleting a role profile or a user
# ---------------------------------------------------------------------------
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
        await _require_active_admin_left(
            event.connection, tenant_id, removed={_grant_key(row) for row in rows}
        )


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
        await _require_active_admin_left(
            TenantConnection(connection, tenant_id), tenant_id, removed=by_tenant[tenant_id]
        )


async def forget_stored_answers(event: WriteEvent) -> None:
    """Delete the answers kept for a deleted user's repeated requests.

    They hold documents as the user saw them. No foreign key does this: the
    same table keeps the answers of service accounts, which are no users
    (:func:`~erp_core.kernel.account_admin.delete_account` deletes those).
    """
    users = {UUID(str(change.old["id"])) for change in event.changes if change.old is not None}
    if event.op != "delete" or not users:
        return
    connection = _across_tenants(event.connection)
    memberships = await connection.fetch(
        "SELECT tenant_id, user_id FROM core.tenant_member WHERE user_id = ANY($1::uuid[])",
        sorted(users),
    )
    for membership in memberships:
        await delete_where(
            TenantConnection(connection, membership["tenant_id"]),
            IDEMPOTENCY_KEY,
            {"user_id": membership["user_id"]},
        )


async def require_identity_user(event: WriteEvent) -> None:
    """Refuse a ``core."user"`` row whose id the sign-in service does not know.

    The check that was the foreign key to ``identity."user"`` (issue #362: the
    identity rows live in the sign-in service's own database). Runs before
    the insert, so a refused row is never written.
    """
    if event.op not in {"insert", "upsert"}:
        return
    wanted = {
        UUID(str(change.new["id"]))
        for change in event.changes
        if change.new is not None and change.new.get("id") is not None
    }
    if not wanted:
        return
    await _require_known_identities(wanted)
    if await _across_tenants(event.connection).fetchval(
        "SELECT 1 FROM core.service_account WHERE auth_user_id = ANY($1::uuid[]) LIMIT 1",
        sorted(wanted),
    ):
        raise errors.ValidationError("a service account can't be a user as well")


def _across_tenants(connection: Connection) -> asyncpg.Connection:
    """An identity belongs to no tenant, so its other uses are looked up in all of them."""
    return connection.unscoped if isinstance(connection, TenantConnection) else connection


async def _require_known_identities(wanted: AbstractSet[UUID]) -> None:
    known = await get_identity_directory().users(wanted)
    unknown = sorted(str(user_id) for user_id in wanted - set(known))
    if unknown:
        raise errors.ValidationError(
            f"unknown sign-in user {', '.join(unknown)}: create the identity user first"
        )


async def require_account_identity(event: WriteEvent) -> None:
    """Refuse a service account without an identity user of its own.

    A person's identity would let the account's secret act under their name, and
    one the sign-in service does not know could never sign in.
    """
    wanted = {
        UUID(str(change.new["auth_user_id"]))
        for change in event.changes
        if change.new is not None
        and (change.old is None or change.old["auth_user_id"] != change.new["auth_user_id"])
    }
    if not wanted:
        return
    await _require_known_identities(wanted)
    if await _across_tenants(event.connection).fetchval(
        'SELECT 1 FROM core."user" WHERE id = ANY($1::uuid[]) LIMIT 1', sorted(wanted)
    ):
        raise errors.ValidationError("a service account needs a sign-in user of its own")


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
    if deactivated:
        await _require_active_admin_left(event.connection, _tenant(event), deactivated=deactivated)


# ---------------------------------------------------------------------------
# Profiles: tenant consistency and derived grants
# ---------------------------------------------------------------------------
async def check_role_profile_role(event: WriteEvent) -> None:
    """Bundle only this tenant's roles into this tenant's profiles."""
    await _require_in_tenant(
        event,
        column="profile_id",
        label="role profile",
        sql=_ROLE_PROFILES_IN_TENANT_SQL,
    )
    await _require_in_tenant(
        event,
        column="role_id",
        label="role",
        sql=_ROLES_IN_TENANT_SQL,
    )


async def check_user_role_profile(event: WriteEvent) -> None:
    """Assign only this tenant's role profiles."""
    await _require_in_tenant(
        event,
        column="profile_id",
        label="role profile",
        sql=_ROLE_PROFILES_IN_TENANT_SQL,
    )


async def check_user_module_profile(event: WriteEvent) -> None:
    """Assign only this tenant's module profiles."""
    await _require_in_tenant(
        event,
        column="profile_id",
        label="module profile",
        sql=_MODULE_PROFILES_IN_TENANT_SQL,
    )


def _changed_ids(changes: Iterable[RowChange], column: str) -> set[UUID]:
    """Every value of ``column`` before or after the write."""
    return {
        UUID(str(row[column]))
        for change in changes
        for row in (change.old, change.new)
        if row is not None and row[column] is not None
    }


async def sync_bundle_grants(event: WriteEvent) -> None:
    """A changed bundle resyncs the derived grants of every assigned user."""
    profiles = _changed_ids(event.changes, "profile_id")
    if profiles:
        await sync_profile_grants(event.connection, profiles=profiles)


async def sync_assignment_grants(event: WriteEvent) -> None:
    """A changed assignment resyncs that user's grants from that profile."""
    profiles = _changed_ids(event.changes, "profile_id")
    if profiles:
        await sync_profile_grants(
            event.connection, profiles=profiles, users=_changed_ids(event.changes, "user_id")
        )


async def set_profile_roles(
    connection: Connection, profile_id: UUID, role_ids: Iterable[UUID], *, tenant_id: UUID
) -> None:
    """Make a role profile's bundle exactly ``role_ids``, by difference.

    Takes the administrator lock first (:func:`lock_admin_roles`), then drops
    only the roles that left the bundle and adds only the missing ones. A
    role that stays keeps its members' derived grants throughout, so
    re-saving the bundle that carries the last administrator grant is a
    no-op, not a refusal. The sync hooks reconcile the members. Shared by
    the access API and the role-profile configuration kind.
    """
    scoped = connection if isinstance(connection, TenantConnection) else None
    scoped = scoped or TenantConnection(connection, tenant_id)
    await lock_admin_roles(scoped, tenant_id)
    wanted = sorted(set(role_ids), key=str)
    await delete_where(
        scoped, ROLE_PROFILE_ROLE, {"profile_id": profile_id, "role_id": NotIn(wanted)}
    )
    present = await scoped.fetch(_BUNDLE_ROLES_SQL, tenant_id, profile_id)
    missing = set(wanted) - {UUID(str(row["role_id"])) for row in present}
    # uq_role_profile_role (profile_id, role_id) has no tenant column: a pair a
    # concurrent writer bundled meanwhile is skipped.
    await upsert_many(
        scoped,
        ROLE_PROFILE_ROLE,
        [{"profile_id": profile_id, "role_id": role_id} for role_id in sorted(missing, key=str)],
        conflict=["profile_id", "role_id"],
        tenant_in_conflict=False,
        update=None,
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


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------
#: Every kernel guard: table, moment and hook, in firing order per table.
KERNEL_GUARDS: Final[tuple[tuple[Table, WriteWhen, WriteHook], ...]] = (
    (TENANT, "after", seed_standard_roles),
    (TENANT, "after", start_counting_erasures),
    (ROLE, "after", protect_administrator_role),
    (USER_ROLE, "after", check_user_role_tenant),
    (USER_ROLE, "before", protect_last_admin_grant),
    (ROLE_PROFILE, "before", protect_admin_grants_of_profile),
    (USER, "before", protect_admin_grants_of_user),
    (USER, "before", forget_stored_answers),
    (USER, "before", require_identity_user),
    (SERVICE_ACCOUNT, "before", require_account_identity),
    (USER_ROLE, "after", ensure_tenant_member),
    (TENANT_MEMBER, "after", protect_last_active_administrator),
    (ROLE_PROFILE_ROLE, "after", check_role_profile_role),
    (USER_ROLE_PROFILE, "after", check_user_role_profile),
    (USER_MODULE_PROFILE, "after", check_user_module_profile),
    (ROLE_PROFILE_ROLE, "after", sync_bundle_grants),
    (USER_ROLE_PROFILE, "after", sync_assignment_grants),
    (DOC_SHARE, "after", check_doc_share),
    (TENANT_MODULE, "before", refuse_kernel_module_row),
)


def register_kernel_guards() -> None:
    """Register the kernel guards as kernel write hooks (idempotent).

    Called by the API, worker and CLI at startup, and when this module is
    imported (:mod:`erp_core.tables` imports it) so that scripts and tests
    writing the guarded tables have them too. A guard already registered is skipped, so
    every call after the first is a no-op.
    """
    for table, when, hook in KERNEL_GUARDS:
        registered = write_hooks.registrations(table.name, when)
        if not any(entry.hook is hook and entry.module is None for entry in registered):
            write_hooks.register(table, hook, when=when)


# Registered on import as well (see :mod:`erp_core.tables`, which imports this
# module): scripts and tests that write guarded tables without an app startup.
register_kernel_guards()
