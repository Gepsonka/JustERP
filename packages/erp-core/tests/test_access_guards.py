"""Kernel access and tenancy guards as write hooks (issue #360).

Each rule used to be a Postgres trigger; it is a kernel write hook now
(:mod:`erp_core.kernel.access_guards`). Every test writes through the write
layer, the way the API, CLI and platform do, and fails when its hook is
removed. Most tests run in one owner transaction that is rolled back; the
concurrency tests commit their seed and clean it up.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from erp_core import errors
from erp_core.config_kinds import KERNEL_KINDS
from erp_core.config_kinds.model import ApplyContext
from erp_core.data import (
    NOW,
    TenantConnection,
    delete,
    delete_where,
    insert,
    raw_write,
    update,
    upsert,
    write_hooks,
)
from erp_core.kernel.access_guards import LastAdministratorError
from erp_core.tables import (
    DOC_SHARE,
    MODULE_PROFILE,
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
from erp_core.testing import create_identity_user, delete_identity_user

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")

pytestmark = pytest.mark.db


@dataclass(frozen=True, slots=True)
class Tenant:
    """One seeded tenant: its id, tenant-scoped connection and role ids."""

    id: UUID
    conn: TenantConnection
    roles: dict[str, UUID]


async def _make_tenant(conn: asyncpg.Connection, tag: str) -> Tenant:
    """A tenant created like the platform does (the hooks seed its roles)."""
    tenant = await insert(
        conn, TENANT, {"name": f"Guards {tag}", "slug": f"g360-{uuid.uuid4().hex}"}
    )
    tenant_id = UUID(str(tenant["id"]))
    scoped = TenantConnection(conn, tenant_id)
    await insert(scoped, ROLE, {"name": "Tenant Admin"})
    await insert(scoped, ROLE, {"name": "Sales User"})
    rows = await scoped.fetch("SELECT id, name FROM core.role WHERE tenant_id = $1", tenant_id)
    return Tenant(tenant_id, scoped, {str(row["name"]): UUID(str(row["id"])) for row in rows})


async def _make_user(conn: asyncpg.Connection, tenant: Tenant) -> UUID:
    user_id = uuid.uuid4()
    await create_identity_user(conn, user_id, f"g360-{user_id.hex}@test.example")
    await insert(conn, USER, {"id": user_id, "active_tenant_id": tenant.id})
    return user_id


async def _grant(tenant: Tenant, user_id: UUID, role: str) -> None:
    await insert(tenant.conn, USER_ROLE, {"user_id": user_id, "role_id": tenant.roles[role]})


async def _grants(tenant: Tenant, user_id: UUID) -> set[tuple[str, UUID | None]]:
    rows = await tenant.conn.fetch(
        "SELECT r.name, ur.granted_via_profile_id FROM core.user_role ur"
        " JOIN core.role r ON r.id = ur.role_id AND r.tenant_id = ur.tenant_id"
        " WHERE ur.tenant_id = $1 AND ur.user_id = $2",
        tenant.id,
        user_id,
    )
    return {(str(row["name"]), row["granted_via_profile_id"]) for row in rows}


@pytest_asyncio.fixture
async def conn() -> AsyncIterator[asyncpg.Connection]:
    """An owner connection in a transaction that is always rolled back."""
    connection = await asyncpg.connect(ADMIN_DSN)
    transaction = connection.transaction()
    await transaction.start()
    try:
        yield connection
    finally:
        await transaction.rollback()
        await connection.close()


@pytest_asyncio.fixture
async def a(conn: asyncpg.Connection) -> Tenant:
    return await _make_tenant(conn, "A")


@pytest_asyncio.fixture
async def b(conn: asyncpg.Connection) -> Tenant:
    return await _make_tenant(conn, "B")


def test_guards_are_kernel_hooks() -> None:
    """Every guard is registered without a module: it runs for every tenant."""
    tables = {
        "core.tenant",
        "core.role",
        "core.user_role",
        "core.tenant_member",
        "core.role_profile_role",
        "core.user_role_profile",
        "core.user_module_profile",
        "core.doc_share",
        "core.role_profile",
        "core.user",
        "meta.tenant_module",
    }
    for table in tables:
        assert write_hooks.has_hooks(table), table
        assert write_hooks.modules(table) == frozenset(), table


# ---------------------------------------------------------------------------
# seed_standard_roles, ensure_tenant_member
# ---------------------------------------------------------------------------
async def test_new_tenant_gets_the_standard_roles(a: Tenant) -> None:
    assert {"Administrator", "System Manager"} <= a.roles.keys()


async def test_first_grant_creates_the_membership_row(conn: asyncpg.Connection, a: Tenant) -> None:
    user_id = await _make_user(conn, a)
    await _grant(a, user_id, "Sales User")
    member = await a.conn.fetchrow(
        "SELECT is_active FROM core.tenant_member WHERE tenant_id = $1 AND user_id = $2",
        a.id,
        user_id,
    )
    assert member is not None
    assert member["is_active"] is True
    # A second grant keeps the one row (and a deactivated row stays deactivated).
    await update(a.conn, TENANT_MEMBER, user_id, {"is_active": False, "deactivated_at": NOW})
    await _grant(a, user_id, "Tenant Admin")
    rows = await a.conn.fetch(
        "SELECT is_active FROM core.tenant_member WHERE tenant_id = $1 AND user_id = $2",
        a.id,
        user_id,
    )
    assert [row["is_active"] for row in rows] == [False]


# ---------------------------------------------------------------------------
# Tenant consistency
# ---------------------------------------------------------------------------
async def test_grant_refuses_another_tenants_role(
    conn: asyncpg.Connection, a: Tenant, b: Tenant
) -> None:
    user_id = await _make_user(conn, a)
    with pytest.raises(errors.ValidationError, match="not a role of this tenant"):
        await insert(a.conn, USER_ROLE, {"user_id": user_id, "role_id": b.roles["Sales User"]})
    assert await _grants(a, user_id) == set()


async def test_bundle_refuses_another_tenants_role_or_profile(a: Tenant, b: Tenant) -> None:
    mine = await insert(a.conn, ROLE_PROFILE, {"name": "Mine"})
    theirs = await insert(b.conn, ROLE_PROFILE, {"name": "Theirs"})
    with pytest.raises(errors.ValidationError, match="not a role of this tenant"):
        await insert(
            a.conn, ROLE_PROFILE_ROLE, {"profile_id": mine["id"], "role_id": b.roles["Sales User"]}
        )
    with pytest.raises(errors.ValidationError, match="not a role profile of this tenant"):
        await insert(
            a.conn,
            ROLE_PROFILE_ROLE,
            {"profile_id": theirs["id"], "role_id": a.roles["Sales User"]},
        )


async def test_assignments_refuse_another_tenants_profiles(
    conn: asyncpg.Connection, a: Tenant, b: Tenant
) -> None:
    user_id = await _make_user(conn, a)
    role_profile = await insert(b.conn, ROLE_PROFILE, {"name": "Theirs"})
    module_profile = await insert(b.conn, MODULE_PROFILE, {"name": "Theirs"})
    with pytest.raises(errors.ValidationError, match="not a role profile of this tenant"):
        await insert(
            a.conn, USER_ROLE_PROFILE, {"user_id": user_id, "profile_id": role_profile["id"]}
        )
    with pytest.raises(errors.ValidationError, match="not a module profile of this tenant"):
        await insert(
            a.conn, USER_MODULE_PROFILE, {"user_id": user_id, "profile_id": module_profile["id"]}
        )


async def test_share_refuses_another_tenants_recipient_or_creator(
    conn: asyncpg.Connection, a: Tenant, b: Tenant
) -> None:
    member, stranger = await _make_user(conn, a), await _make_user(conn, b)
    share = {"entity_key": "t360.Widget", "document_id": uuid.uuid4()}
    with pytest.raises(errors.ValidationError, match=r"recipient .* is not a member"):
        await insert(a.conn, DOC_SHARE, {**share, "shared_with_user_id": stranger})
    with pytest.raises(errors.ValidationError, match=r"creator .* is not a member"):
        await insert(
            a.conn, DOC_SHARE, {**share, "shared_with_user_id": member, "created_by": stranger}
        )
    stored = await insert(a.conn, DOC_SHARE, {**share, "shared_with_user_id": member})
    assert stored["shared_with_user_id"] == member


# ---------------------------------------------------------------------------
# sync_profile_grants
# ---------------------------------------------------------------------------
async def test_profile_grants_follow_bundle_and_assignment(
    conn: asyncpg.Connection, a: Tenant
) -> None:
    user_id = await _make_user(conn, a)
    profile = await insert(a.conn, ROLE_PROFILE, {"name": "Warehouse"})
    profile_id = profile["id"]
    await insert(
        a.conn, ROLE_PROFILE_ROLE, {"profile_id": profile_id, "role_id": a.roles["Sales User"]}
    )
    # Assigning grants the bundle with provenance (and a membership row).
    await insert(a.conn, USER_ROLE_PROFILE, {"user_id": user_id, "profile_id": profile_id})
    assert await _grants(a, user_id) == {("Sales User", profile_id)}
    # Growing the bundle grants the new role to assigned users.
    await insert(
        a.conn, ROLE_PROFILE_ROLE, {"profile_id": profile_id, "role_id": a.roles["System Manager"]}
    )
    assert await _grants(a, user_id) == {("Sales User", profile_id), ("System Manager", profile_id)}
    # A direct grant of the same role survives the bundle shrinking.
    await _grant(a, user_id, "Sales User")
    await delete(a.conn, ROLE_PROFILE_ROLE, (profile_id, a.roles["Sales User"]))
    assert await _grants(a, user_id) == {("Sales User", None), ("System Manager", profile_id)}
    # Unassigning drops every synced grant, never the direct one.
    await delete(a.conn, USER_ROLE_PROFILE, (user_id, profile_id))
    assert await _grants(a, user_id) == {("Sales User", None)}


async def test_profile_sync_leaves_other_profiles_and_users_alone(
    conn: asyncpg.Connection, a: Tenant
) -> None:
    first, second = await _make_user(conn, a), await _make_user(conn, a)
    one = (await insert(a.conn, ROLE_PROFILE, {"name": "One"}))["id"]
    two = (await insert(a.conn, ROLE_PROFILE, {"name": "Two"}))["id"]
    for profile_id in (one, two):
        await insert(
            a.conn, ROLE_PROFILE_ROLE, {"profile_id": profile_id, "role_id": a.roles["Sales User"]}
        )
    for user_id in (first, second):
        await insert(a.conn, USER_ROLE_PROFILE, {"user_id": user_id, "profile_id": one})
    await insert(a.conn, USER_ROLE_PROFILE, {"user_id": first, "profile_id": two})
    await delete(a.conn, USER_ROLE_PROFILE, (first, one))
    assert await _grants(a, first) == {("Sales User", two)}
    assert await _grants(a, second) == {("Sales User", one)}


# ---------------------------------------------------------------------------
# Administrator guards
# ---------------------------------------------------------------------------
async def test_administrator_role_cannot_be_removed_or_renamed(a: Tenant) -> None:
    with pytest.raises(errors.ValidationError, match="Administrator role cannot be removed"):
        await delete(a.conn, ROLE, a.roles["Administrator"])
    with pytest.raises(errors.ValidationError, match="Administrator role cannot be removed"):
        await update(a.conn, ROLE, a.roles["Administrator"], {"name": "Owner"})
    # Other edits of it, and other roles, stay possible.
    await update(a.conn, ROLE, a.roles["Administrator"], {"description": "Owner"})
    await update(a.conn, ROLE, a.roles["Sales User"], {"name": "Sales"})
    await delete(a.conn, ROLE, a.roles["Sales User"])


@pytest.mark.parametrize("role", ["Administrator", "Tenant Admin"])
async def test_last_admin_grant_cannot_go(conn: asyncpg.Connection, a: Tenant, role: str) -> None:
    owner, other = await _make_user(conn, a), await _make_user(conn, a)
    await _grant(a, owner, role)
    with pytest.raises(LastAdministratorError):
        await delete_where(a.conn, USER_ROLE, {"user_id": owner, "role_id": a.roles[role]})
    # Moving the last grant to another role or user removes it too.
    with pytest.raises(LastAdministratorError):
        await update(a.conn, USER_ROLE, (owner, a.roles[role], None), {"user_id": other})
    # With a second holder, one grant may go; then the other is the last.
    await _grant(a, other, role)
    await delete_where(a.conn, USER_ROLE, {"user_id": owner, "role_id": a.roles[role]})
    with pytest.raises(LastAdministratorError):
        await delete_where(a.conn, USER_ROLE, {"user_id": other})
    assert (role, None) in await _grants(a, other)


async def test_grant_removal_needs_an_active_holder_left(
    conn: asyncpg.Connection, a: Tenant
) -> None:
    """One rule for every guard: an inactive holder does not keep the role."""
    owner, other = await _make_user(conn, a), await _make_user(conn, a)
    for user_id in (owner, other):
        await _grant(a, user_id, "Administrator")
    await update(a.conn, TENANT_MEMBER, other, {"is_active": False, "deactivated_at": NOW})
    with pytest.raises(LastAdministratorError):
        await delete_where(a.conn, USER_ROLE, {"user_id": owner})
    # Removing the inactive holder's grant leaves the active one: allowed.
    await delete_where(a.conn, USER_ROLE, {"user_id": other})


async def test_bulk_removal_of_every_admin_grant_is_refused(
    conn: asyncpg.Connection, a: Tenant
) -> None:
    first, second = await _make_user(conn, a), await _make_user(conn, a)
    for user_id in (first, second):
        await _grant(a, user_id, "Administrator")
    with pytest.raises(LastAdministratorError):
        await delete_where(a.conn, USER_ROLE, {"role_id": a.roles["Administrator"]})


async def test_last_admin_guard_holds_on_raw_writes(conn: asyncpg.Connection, a: Tenant) -> None:
    owner = await _make_user(conn, a)
    await _grant(a, owner, "Administrator")
    with pytest.raises(LastAdministratorError):
        await raw_write(
            a.conn,
            USER_ROLE,
            "DELETE FROM core.user_role WHERE tenant_id = $1 AND user_id = $2 RETURNING *",
            a.id,
            owner,
            op="delete",
            pre_read={"user_id": owner},
        )
    assert ("Administrator", None) in await _grants(a, owner)


async def test_profile_derived_last_admin_grant_cannot_go(
    conn: asyncpg.Connection, a: Tenant
) -> None:
    owner = await _make_user(conn, a)
    profile_id = (await insert(a.conn, ROLE_PROFILE, {"name": "Owners"}))["id"]
    await insert(
        a.conn, ROLE_PROFILE_ROLE, {"profile_id": profile_id, "role_id": a.roles["Administrator"]}
    )
    await insert(a.conn, USER_ROLE_PROFILE, {"user_id": owner, "profile_id": profile_id})
    with pytest.raises(LastAdministratorError):
        await delete(a.conn, USER_ROLE_PROFILE, (owner, profile_id))
    with pytest.raises(LastAdministratorError):
        await delete(a.conn, ROLE_PROFILE_ROLE, (profile_id, a.roles["Administrator"]))
    assert await _grants(a, owner) == {("Administrator", profile_id)}


async def test_last_active_admin_cannot_be_deactivated(conn: asyncpg.Connection, a: Tenant) -> None:
    owner, other = await _make_user(conn, a), await _make_user(conn, a)
    await _grant(a, owner, "Tenant Admin")
    await _grant(a, other, "Sales User")
    inactive = {"is_active": False, "deactivated_at": NOW}
    with pytest.raises(LastAdministratorError):
        await update(a.conn, TENANT_MEMBER, owner, inactive)
    # The API's upsert path is guarded the same way.
    with pytest.raises(LastAdministratorError):
        await upsert(
            a.conn,
            TENANT_MEMBER,
            {"user_id": owner, **inactive},
            conflict=("user_id",),
            update=inactive,
        )
    # An inactive holder does not count: the other admin must be active.
    await _grant(a, other, "Tenant Admin")
    await update(a.conn, TENANT_MEMBER, other, inactive)
    with pytest.raises(LastAdministratorError):
        await update(a.conn, TENANT_MEMBER, owner, inactive)
    await update(a.conn, TENANT_MEMBER, other, {"is_active": True, "deactivated_at": None})
    await update(a.conn, TENANT_MEMBER, owner, inactive)
    # A non-admin is deactivated freely.
    member = await _make_user(conn, a)
    await _grant(a, member, "Sales User")
    await update(a.conn, TENANT_MEMBER, member, inactive)


async def test_deleting_the_profile_of_the_last_admin_is_refused(
    conn: asyncpg.Connection, a: Tenant
) -> None:
    owner, member = await _make_user(conn, a), await _make_user(conn, a)
    profile_id = (await insert(a.conn, ROLE_PROFILE, {"name": "Owners"}))["id"]
    await insert(
        a.conn, ROLE_PROFILE_ROLE, {"profile_id": profile_id, "role_id": a.roles["Administrator"]}
    )
    await insert(a.conn, USER_ROLE_PROFILE, {"user_id": owner, "profile_id": profile_id})
    with pytest.raises(LastAdministratorError):
        await delete(a.conn, ROLE_PROFILE, profile_id)
    # An inactive direct holder does not count; an active one does.
    await _grant(a, member, "Administrator")
    await update(a.conn, TENANT_MEMBER, member, {"is_active": False, "deactivated_at": NOW})
    with pytest.raises(LastAdministratorError):
        await delete(a.conn, ROLE_PROFILE, profile_id)
    await update(a.conn, TENANT_MEMBER, member, {"is_active": True, "deactivated_at": None})
    await delete(a.conn, ROLE_PROFILE, profile_id)
    assert await _grants(a, owner) == set()


async def test_deleting_the_last_admin_user_is_refused(
    conn: asyncpg.Connection, a: Tenant, b: Tenant
) -> None:
    owner = await _make_user(conn, a)
    await _grant(a, owner, "Tenant Admin")
    # The user also administers tenant B, together with another admin there:
    # tenant A alone refuses.
    other_b = await _make_user(conn, b)
    await insert(b.conn, USER_ROLE, {"user_id": owner, "role_id": b.roles["Tenant Admin"]})
    await _grant(b, other_b, "Tenant Admin")
    with pytest.raises(LastAdministratorError):
        await delete(conn, USER, owner)
    second = await _make_user(conn, a)
    await _grant(a, second, "Tenant Admin")
    await delete(conn, USER, owner)
    assert await _grants(a, owner) == set()


async def test_roles_without_an_active_holder_are_not_held_to_the_rule(
    conn: asyncpg.Connection, a: Tenant
) -> None:
    """Only a role that had an active holder must keep one (the old trigger's leniency).

    O actively holds Tenant Admin; B and C, both deactivated, hold
    Administrator. Revoking B's Administrator grant makes nothing worse.
    """
    owner, b_user, c_user = [await _make_user(conn, a) for _ in range(3)]
    await _grant(a, owner, "Tenant Admin")
    # Deactivated while plain members, granted Administrator afterwards.
    for user_id in (b_user, c_user):
        await _grant(a, user_id, "Sales User")
        await update(a.conn, TENANT_MEMBER, user_id, {"is_active": False, "deactivated_at": NOW})
        await _grant(a, user_id, "Administrator")
    await delete_where(a.conn, USER_ROLE, {"user_id": b_user, "role_id": a.roles["Administrator"]})
    # The other direction: a role that had an active holder keeps one.
    with pytest.raises(LastAdministratorError):
        await delete_where(a.conn, USER_ROLE, {"user_id": owner})


async def test_role_profile_config_kind_resaves_the_last_admin_bundle(
    conn: asyncpg.Connection, a: Tenant
) -> None:
    """Applying an unchanged bundle is a no-op, even for the only admin's profile."""
    owner = await _make_user(conn, a)
    profile = {"name": "Owners", "description": None, "roles": ["Administrator"]}
    kind = next(item for item in KERNEL_KINDS if item.name == "role_profiles")
    ctx = ApplyContext(connection=a.conn, tenant_id=a.id)
    await kind.apply_item(ctx, profile, "create")
    profile_id = await a.conn.fetchval(
        "SELECT id FROM core.role_profile WHERE tenant_id = $1 AND name = 'Owners'", a.id
    )
    await insert(a.conn, USER_ROLE_PROFILE, {"user_id": owner, "profile_id": profile_id})
    assert await kind.apply_item(ctx, profile, "update") == "updated"
    assert await kind.apply_item(
        ctx, {**profile, "roles": ["Administrator", "Sales User"]}, "update"
    )
    assert await _grants(a, owner) == {
        ("Administrator", profile_id),
        ("Sales User", profile_id),
    }
    with pytest.raises(LastAdministratorError):
        await kind.apply_item(ctx, {**profile, "roles": ["Sales User"]}, "update")


# ---------------------------------------------------------------------------
# meta.tenant_module: the kernel is never a module row
# ---------------------------------------------------------------------------
async def test_kernel_cannot_become_a_module_row(a: Tenant) -> None:
    with pytest.raises(errors.ValidationError, match="core is the kernel"):
        await insert(a.conn, TENANT_MODULE, {"module": "core", "state": "disabled"})
    with pytest.raises(errors.ValidationError, match="core is the kernel"):
        await upsert(
            a.conn,
            TENANT_MODULE,
            {"module": "core", "state": "disabled"},
            conflict=["module"],
            update=["state"],
        )
    stored = await a.conn.fetchval(
        "SELECT count(*) FROM meta.tenant_module WHERE tenant_id = $1 AND module = 'core'", a.id
    )
    assert stored == 0


async def test_kernel_row_guard_fires_per_tenant_on_platform_writes(
    conn: asyncpg.Connection, a: Tenant, b: Tenant
) -> None:
    # A stray core row (owner SQL bypasses the hooks) cannot be disabled
    # through the platform's all-tenant raw write either.
    for tenant in (a, b):
        await conn.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state)"
            " VALUES ($1, 'core', 'enabled')",
            tenant.id,
        )
    with pytest.raises(errors.ValidationError, match="core is the kernel"):
        await raw_write(
            conn,
            TENANT_MODULE,
            "UPDATE meta.tenant_module SET state = 'disabled' WHERE module = $1 RETURNING *",
            "core",
            op="update",
            pre_read={"module": "core"},
            all_tenants=True,
        )
    # Removing a stray row stays allowed.
    await delete_where(a.conn, TENANT_MODULE, {"module": "core"})


# ---------------------------------------------------------------------------
# Race safety: concurrent removals of the last two administrators
# ---------------------------------------------------------------------------
@pytest_asyncio.fixture
async def committed() -> AsyncIterator[tuple[Tenant, UUID, UUID]]:
    """A committed tenant with exactly two administrators (cleaned up after)."""
    owner = await asyncpg.connect(ADMIN_DSN)
    users: list[UUID] = []
    tenant: Tenant | None = None
    try:
        async with owner.transaction():
            tenant = await _make_tenant(owner, "race")
            users = [await _make_user(owner, tenant) for _ in range(2)]
            for user_id in users:
                await _grant(tenant, user_id, "Administrator")
        yield tenant, users[0], users[1]
    finally:
        for user_id in users:
            await delete_identity_user(owner, user_id)
        if tenant is not None:
            await owner.execute("DELETE FROM core.tenant WHERE id = $1", tenant.id)
        await owner.close()


type Write = Callable[[TenantConnection], Awaitable[object]]


async def _race(tenant_id: UUID, writes: list[Write]) -> list[BaseException | None]:
    """Run one write per connection concurrently; each commits or fails."""

    async def run(write: Write) -> BaseException | None:
        connection = await asyncpg.connect(ADMIN_DSN)
        try:
            async with connection.transaction():
                await write(TenantConnection(connection, tenant_id))
                await asyncio.sleep(0.2)  # hold the locks: the other write must wait
        except (errors.DomainError, asyncpg.PostgresError) as exc:
            return exc
        else:
            return None
        finally:
            await connection.close()

    return list(await asyncio.gather(*(run(write) for write in writes)))


async def test_concurrent_grant_removals_leave_one_administrator(
    committed: tuple[Tenant, UUID, UUID],
) -> None:
    tenant, first, second = committed
    role_id = tenant.roles["Administrator"]

    def remove(user_id: UUID) -> Write:
        return lambda conn: delete_where(conn, USER_ROLE, {"user_id": user_id, "role_id": role_id})

    outcomes = await _race(tenant.id, [remove(first), remove(second)])
    assert sum(outcome is None for outcome in outcomes) == 1, outcomes
    assert any(isinstance(outcome, LastAdministratorError) for outcome in outcomes), outcomes
    owner = await asyncpg.connect(ADMIN_DSN)
    try:
        left = await owner.fetchval(
            "SELECT count(*) FROM core.user_role WHERE tenant_id = $1 AND role_id = $2",
            tenant.id,
            role_id,
        )
    finally:
        await owner.close()
    assert left == 1


async def test_concurrent_deactivation_and_grant_removal_leave_one_administrator(
    committed: tuple[Tenant, UUID, UUID],
) -> None:
    """Deactivating one administrator while removing the other's grant: one wins."""
    tenant, first, second = committed
    role_id = tenant.roles["Administrator"]
    inactive = {"is_active": False, "deactivated_at": NOW}

    def deactivate(conn: TenantConnection) -> Awaitable[object]:
        return update(conn, TENANT_MEMBER, first, inactive)

    def remove(conn: TenantConnection) -> Awaitable[object]:
        return delete_where(conn, USER_ROLE, {"user_id": second, "role_id": role_id})

    outcomes = await _race(tenant.id, [deactivate, remove])
    assert sum(outcome is None for outcome in outcomes) == 1, outcomes
    assert any(isinstance(outcome, LastAdministratorError) for outcome in outcomes), outcomes


async def test_concurrent_deactivations_leave_one_active_administrator(
    committed: tuple[Tenant, UUID, UUID],
) -> None:
    tenant, first, second = committed
    inactive = {"is_active": False, "deactivated_at": NOW}

    def deactivate(user_id: UUID) -> Write:
        return lambda conn: update(conn, TENANT_MEMBER, user_id, inactive)

    outcomes = await _race(tenant.id, [deactivate(first), deactivate(second)])
    assert sum(outcome is None for outcome in outcomes) == 1, outcomes
    assert any(isinstance(outcome, LastAdministratorError) for outcome in outcomes), outcomes
