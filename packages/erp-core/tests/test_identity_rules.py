"""The sign-in rules that left the database (issue #362, part 2).

Each was a SQL function or a foreign key next to the ``identity`` schema;
now identity lives in the sign-in service's own database and the rules are
Python:

* :func:`erp_core.kernel.claims.token_claims` (was ``core.token_claims``);
* :func:`erp_core.kernel.directory.list_tenant_users` (was ``core.list_tenant_users``)
  and :func:`~erp_core.kernel.directory.member_emails` (was
  ``notifications.recipient_email``);
* :func:`erp_core.kernel.invitations.check_invitation_acceptance`
  (was ``core.check_invitation_acceptance``);
* the kernel write hook that refuses a ``core."user"`` row the sign-in
  service does not know (was ``fk_user_id``).

Each test fails when its rule is removed. The identity directory is the
test one the erp-core pytest plugin installs (the identity database).
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator, Iterable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import asyncpg
import pytest
from erp_core import errors
from erp_core.data import delete, insert
from erp_core.identity import IdentityUser, get_identity_directory, set_identity_directory
from erp_core.kernel.access_guards import register_kernel_guards
from erp_core.kernel.claims import token_claims
from erp_core.kernel.directory import list_tenant_users, member_emails
from erp_core.kernel.invitations import check_invitation_acceptance
from erp_core.tables import TENANT_MEMBER, USER
from erp_core.testing import create_identity_user, delete_identity_user
from erp_core.testing.identity import identity_connection

pytestmark = pytest.mark.db


def _database_url() -> str:
    return os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")


@dataclass
class World:
    """Two tenants, three people and their roles."""

    conn: asyncpg.Connection
    tenant_a: UUID
    tenant_b: UUID
    clerk_a: UUID
    viewer_a: UUID
    admin_b: UUID
    alice: UUID
    bob: UUID
    carol: UUID
    suffix: str

    def email(self, name: str) -> str:
        return f"{name}-{self.suffix}@example.com"


@pytest.fixture
async def world() -> AsyncIterator[World]:
    try:
        conn = await asyncpg.connect(_database_url())
    except (OSError, asyncpg.PostgresError) as exc:
        pytest.skip(f"no live database: {exc}")
    suffix = uuid.uuid4().hex[:8]
    tenant_a, tenant_b = uuid.uuid4(), uuid.uuid4()
    clerk_a, viewer_a, admin_b = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    alice, bob, carol = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    world = World(conn, tenant_a, tenant_b, clerk_a, viewer_a, admin_b, alice, bob, carol, suffix)
    await conn.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, 'Rules A', $2), ($3, 'Rules B', $4)",
        tenant_a,
        f"rules-a-{suffix}",
        tenant_b,
        f"rules-b-{suffix}",
    )
    await conn.execute(
        "INSERT INTO core.role (id, tenant_id, name) VALUES"
        " ($1, $4, 'Viewer'), ($2, $4, 'Clerk'), ($3, $5, 'Tenant Admin')",
        viewer_a,
        clerk_a,
        admin_b,
        tenant_a,
        tenant_b,
    )
    for user, name in ((alice, "alice"), (bob, "bob"), (carol, "carol")):
        await create_identity_user(conn, user, world.email(name))
        await conn.execute('INSERT INTO core."user" (id) VALUES ($1)', user)
    try:
        yield world
    finally:
        await conn.execute(
            "DELETE FROM core.service_account WHERE tenant_id = ANY($1::uuid[])",
            [tenant_a, tenant_b],
        )
        await conn.execute(
            "DELETE FROM core.platform_admin WHERE user_id = ANY($1::uuid[])", [alice, bob, carol]
        )
        await conn.execute(
            'UPDATE core."user" SET active_tenant_id = NULL WHERE id = ANY($1::uuid[])',
            [alice, bob, carol],
        )
        await conn.execute(
            "DELETE FROM core.tenant WHERE id = ANY($1::uuid[])", [tenant_a, tenant_b]
        )
        for user in (alice, bob, carol):
            await delete_identity_user(conn, user)
        await conn.close()


async def _grant(conn: asyncpg.Connection, tenant: UUID, user: UUID, role: UUID, age: str) -> None:
    """Grant ``role`` as if it happened ``age`` ago (``'2 days'``)."""
    await conn.execute(
        "INSERT INTO core.user_role (tenant_id, user_id, role_id, granted_at)"
        " VALUES ($1, $2, $3, now() - $4::text::interval)",
        tenant,
        user,
        role,
        age,
    )


# ---------------------------------------------------------------------------
# Token claims
# ---------------------------------------------------------------------------
async def test_claims_stamp_the_only_tenant_and_its_sorted_roles(world: World) -> None:
    await _grant(world.conn, world.tenant_a, world.alice, world.viewer_a, "1 day")
    await _grant(world.conn, world.tenant_a, world.alice, world.clerk_a, "2 days")
    assert await token_claims(world.conn, world.alice) == {
        "tenant_id": str(world.tenant_a),
        "principal_type": "user",
        "roles": ["Clerk", "Viewer"],
        "platform_admin": False,
    }


async def test_claims_roles_are_the_stamped_tenants_only(world: World) -> None:
    await _grant(world.conn, world.tenant_a, world.alice, world.clerk_a, "1 day")
    await _grant(world.conn, world.tenant_b, world.alice, world.admin_b, "2 days")
    await world.conn.execute(
        'UPDATE core."user" SET active_tenant_id = $2 WHERE id = $1', world.alice, world.tenant_a
    )
    claims = await token_claims(world.conn, world.alice) or {}
    assert claims["roles"] == ["Clerk"]


async def test_claims_prefer_the_stored_active_tenant(world: World) -> None:
    # The most recent grant is in A, but B is the stored active tenant.
    await _grant(world.conn, world.tenant_a, world.alice, world.clerk_a, "1 day")
    await _grant(world.conn, world.tenant_b, world.alice, world.admin_b, "5 days")
    await world.conn.execute(
        'UPDATE core."user" SET active_tenant_id = $2 WHERE id = $1', world.alice, world.tenant_b
    )
    claims = await token_claims(world.conn, world.alice) or {}
    assert claims["tenant_id"] == str(world.tenant_b)
    assert claims["roles"] == ["Tenant Admin"]


async def test_claims_ignore_a_stale_active_tenant(world: World) -> None:
    # Active tenant B, but no role there any more: fall back to A.
    await _grant(world.conn, world.tenant_a, world.alice, world.clerk_a, "1 day")
    await world.conn.execute(
        'UPDATE core."user" SET active_tenant_id = $2 WHERE id = $1', world.alice, world.tenant_b
    )
    assert (await token_claims(world.conn, world.alice) or {})["tenant_id"] == str(world.tenant_a)


async def test_claims_fall_back_to_the_most_recent_grant(world: World) -> None:
    await _grant(world.conn, world.tenant_a, world.alice, world.clerk_a, "5 days")
    await _grant(world.conn, world.tenant_b, world.alice, world.admin_b, "1 day")
    assert (await token_claims(world.conn, world.alice) or {})["tenant_id"] == str(world.tenant_b)


async def _deactivate(w: World, tenant: UUID, user: UUID) -> None:
    await w.conn.execute(
        "INSERT INTO core.tenant_member (tenant_id, user_id, is_active, deactivated_at)"
        " VALUES ($1, $2, FALSE, now()) ON CONFLICT (tenant_id, user_id)"
        " DO UPDATE SET is_active = FALSE, deactivated_at = now()",
        tenant,
        user,
    )


async def _suspend(w: World, tenant: UUID) -> None:
    await w.conn.execute("UPDATE core.tenant SET status = 'suspended' WHERE id = $1", tenant)


async def _claimed(w: World) -> dict[str, Any]:
    return await token_claims(w.conn, w.alice) or {}


async def test_deactivated_in_the_active_tenant_goes_on_in_another(world: World) -> None:
    """Being put out of one tenant locks nobody out of the others (issue #397)."""
    await _grant(world.conn, world.tenant_a, world.alice, world.clerk_a, "1 day")
    await _grant(world.conn, world.tenant_b, world.alice, world.admin_b, "2 days")
    await world.conn.execute(
        'UPDATE core."user" SET active_tenant_id = $1 WHERE id = $2', world.tenant_a, world.alice
    )
    await _deactivate(world, world.tenant_a, world.alice)
    assert (await _claimed(world))["tenant_id"] == str(world.tenant_b)
    await _deactivate(world, world.tenant_b, world.alice)
    assert "tenant_id" not in await _claimed(world)


async def test_a_suspended_tenant_is_named_without_roles(world: World) -> None:
    """The stored tenant stays the one somebody is in, so the app can say it is suspended."""
    await _grant(world.conn, world.tenant_a, world.alice, world.clerk_a, "2 days")
    await _grant(world.conn, world.tenant_b, world.alice, world.admin_b, "1 day")
    await world.conn.execute(
        'UPDATE core."user" SET active_tenant_id = $1 WHERE id = $2', world.tenant_a, world.alice
    )
    await _suspend(world, world.tenant_a)
    claims = await _claimed(world)
    assert (claims["tenant_id"], claims["roles"]) == (str(world.tenant_a), [])


async def test_nobody_is_sent_to_a_suspended_tenant_while_there_is_another(world: World) -> None:
    await _grant(world.conn, world.tenant_a, world.alice, world.clerk_a, "2 days")
    await _grant(world.conn, world.tenant_b, world.alice, world.admin_b, "1 day")
    await _suspend(world, world.tenant_b)
    assert (await _claimed(world))["tenant_id"] == str(world.tenant_a)


async def test_claims_flag_platform_admins_only(world: World) -> None:
    await _grant(world.conn, world.tenant_a, world.alice, world.clerk_a, "1 day")
    await _grant(world.conn, world.tenant_a, world.bob, world.clerk_a, "1 day")
    await world.conn.execute("INSERT INTO core.platform_admin (user_id) VALUES ($1)", world.alice)
    assert (await token_claims(world.conn, world.alice) or {})["platform_admin"] is True
    assert (await token_claims(world.conn, world.bob) or {})["platform_admin"] is False


async def test_the_identity_of_a_service_account_gets_no_claims(world: World) -> None:
    # Its tokens come from a secret only, even with a role grant and platform admin.
    await _grant(world.conn, world.tenant_b, world.carol, world.admin_b, "1 day")
    await world.conn.execute("INSERT INTO core.platform_admin (user_id) VALUES ($1)", world.carol)
    await world.conn.execute(
        "INSERT INTO core.service_account (tenant_id, auth_user_id, name) VALUES ($1, $2, 'Shop')",
        world.tenant_a,
        world.carol,
    )
    assert await token_claims(world.conn, world.carol) is None
    await world.conn.execute(
        "UPDATE core.service_account SET deleted_at = now() WHERE auth_user_id = $1", world.carol
    )
    assert await token_claims(world.conn, world.carol) is None


async def test_claims_without_membership_carry_no_tenant(world: World) -> None:
    assert await token_claims(world.conn, world.bob) == {
        "principal_type": "user",
        "roles": [],
        "platform_admin": False,
    }
    assert await token_claims(world.conn, uuid.uuid4()) == {
        "principal_type": "user",
        "roles": [],
        "platform_admin": False,
    }
    assert await token_claims(world.conn, None) == {}


# ---------------------------------------------------------------------------
# Tenant member directory
# ---------------------------------------------------------------------------
async def test_directory_lists_role_holders_by_address_with_sign_in_facts(world: World) -> None:
    await _grant(world.conn, world.tenant_a, world.bob, world.viewer_a, "1 day")
    await _grant(world.conn, world.tenant_a, world.alice, world.clerk_a, "1 day")
    await _grant(world.conn, world.tenant_a, world.alice, world.viewer_a, "1 day")
    async with identity_connection(world.conn) as identity:
        await identity.execute(
            "UPDATE identity.\"user\" SET last_sign_in_at = '2026-01-02T03:04:05Z' WHERE id = $1",
            world.alice,
        )
    rows = await list_tenant_users(world.conn, world.tenant_a)
    assert [row["email"] for row in rows] == [world.email("alice"), world.email("bob")]
    alice = rows[0]
    assert alice["user_id"] == world.alice
    assert alice["roles"] == ["Clerk", "Viewer"]
    assert alice["last_sign_in_at"].isoformat() == "2026-01-02T03:04:05+00:00"
    # No membership row: active, of type system.
    assert alice["is_active"] is True
    assert alice["user_type"] == "system"


async def test_directory_leaves_out_users_without_a_role_in_the_tenant(world: World) -> None:
    await _grant(world.conn, world.tenant_a, world.alice, world.clerk_a, "1 day")
    await _grant(world.conn, world.tenant_b, world.bob, world.admin_b, "1 day")
    rows = await list_tenant_users(world.conn, world.tenant_a)
    assert [row["user_id"] for row in rows] == [world.alice]
    assert await list_tenant_users(world.conn, world.tenant_a, user_id=world.bob) == []


async def _profiles(world: World, tenant: UUID, name: str) -> tuple[UUID, UUID]:
    """A role profile and a module profile named ``name`` in ``tenant``."""
    role_profile = await world.conn.fetchval(
        "INSERT INTO core.role_profile (tenant_id, name) VALUES ($1, $2) RETURNING id", tenant, name
    )
    module_profile = await world.conn.fetchval(
        "INSERT INTO core.module_profile (tenant_id, name) VALUES ($1, $2) RETURNING id",
        tenant,
        name,
    )
    return role_profile, module_profile


async def _assign(world: World, tenant: UUID, user: UUID, profiles: tuple[UUID, UUID]) -> None:
    """Assign both profiles as rows of ``tenant`` (raw: no tenant check runs)."""
    role_profile, module_profile = profiles
    await world.conn.execute(
        "INSERT INTO core.user_role_profile (tenant_id, user_id, profile_id) VALUES ($1, $2, $3)",
        tenant,
        user,
        role_profile,
    )
    await world.conn.execute(
        "INSERT INTO core.user_module_profile (tenant_id, user_id, profile_id) VALUES ($1, $2, $3)",
        tenant,
        user,
        module_profile,
    )


async def test_directory_shows_only_the_tenants_own_roles(world: World) -> None:
    await _grant(world.conn, world.tenant_a, world.alice, world.clerk_a, "1 day")
    await _grant(world.conn, world.tenant_b, world.alice, world.admin_b, "1 day")
    [row] = await list_tenant_users(world.conn, world.tenant_a)
    assert row["roles"] == ["Clerk"]


async def test_directory_shows_only_the_tenants_own_profiles(world: World) -> None:
    await _grant(world.conn, world.tenant_a, world.alice, world.clerk_a, "1 day")
    await _grant(world.conn, world.tenant_b, world.alice, world.admin_b, "1 day")
    own = await _profiles(world, world.tenant_a, "Sales A")
    other = await _profiles(world, world.tenant_b, "Sales B")
    await _assign(world, world.tenant_a, world.alice, own)
    await _assign(world, world.tenant_b, world.alice, other)
    # A row of tenant A naming tenant B's profiles: never shown either.
    await _assign(world, world.tenant_a, world.alice, other)
    [row] = await list_tenant_users(world.conn, world.tenant_a)
    assert row["role_profiles"] == ["Sales A"]
    assert row["module_profiles"] == ["Sales A"]


async def test_directory_leaves_out_members_the_sign_in_service_does_not_know(
    world: World,
) -> None:
    ghost = uuid.uuid4()
    await world.conn.execute('INSERT INTO core."user" (id) VALUES ($1)', ghost)
    try:
        await _grant(world.conn, world.tenant_a, ghost, world.clerk_a, "1 day")
        await _grant(world.conn, world.tenant_a, world.alice, world.clerk_a, "1 day")
        rows = await list_tenant_users(world.conn, world.tenant_a)
        assert [row["user_id"] for row in rows] == [world.alice]
    finally:
        await world.conn.execute("DELETE FROM core.user_role WHERE user_id = $1", ghost)
        await world.conn.execute("DELETE FROM core.tenant_member WHERE user_id = $1", ghost)
        await world.conn.execute('DELETE FROM core."user" WHERE id = $1', ghost)


async def test_directory_reads_the_membership_state(world: World) -> None:
    await _grant(world.conn, world.tenant_a, world.alice, world.clerk_a, "1 day")
    await world.conn.execute(
        "INSERT INTO core.tenant_member (tenant_id, user_id, is_active, user_type, deactivated_at)"
        " VALUES ($1, $2, false, 'portal', now())",
        world.tenant_a,
        world.alice,
    )
    [row] = await list_tenant_users(world.conn, world.tenant_a, user_id=world.alice)
    assert row["is_active"] is False
    assert row["user_type"] == "portal"
    assert row["deactivated_at"] is not None


class _CountingDirectory:
    """The installed directory, counting the bulk lookups that reach it."""

    def __init__(self) -> None:
        self.inner = get_identity_directory()
        self.lookups = 0

    def __getattr__(self, name: str) -> object:
        return getattr(self.inner, name)

    async def users(self, user_ids: Iterable[UUID]) -> dict[UUID, IdentityUser]:
        self.lookups += 1
        return await self.inner.users(user_ids)


async def test_member_emails_are_the_tenants_role_holders_in_one_lookup(world: World) -> None:
    ghost = uuid.uuid4()
    await world.conn.execute('INSERT INTO core."user" (id) VALUES ($1)', ghost)
    counting = _CountingDirectory()
    set_identity_directory(counting)  # type: ignore[arg-type]
    try:
        await _grant(world.conn, world.tenant_a, world.alice, world.clerk_a, "1 day")
        await _grant(world.conn, world.tenant_a, world.bob, world.viewer_a, "1 day")
        await _grant(world.conn, world.tenant_b, world.carol, world.admin_b, "1 day")
        await _grant(world.conn, world.tenant_a, ghost, world.clerk_a, "1 day")
        emails = await member_emails(
            world.conn, world.tenant_a, [world.alice, world.bob, world.carol, ghost, world.alice]
        )
        # Carol holds no role in tenant A; the ghost is unknown to the sign-in service.
        assert emails == {world.alice: world.email("alice"), world.bob: world.email("bob")}
        assert counting.lookups == 1
        assert await member_emails(world.conn, world.tenant_a, [world.carol]) == {}
        assert counting.lookups == 1
        # Nothing of the tenant's goes out to somebody who was put out of it.
        await world.conn.execute(
            "INSERT INTO core.tenant_member (tenant_id, user_id, is_active, deactivated_at)"
            " VALUES ($1, $2, FALSE, now()) ON CONFLICT (tenant_id, user_id)"
            " DO UPDATE SET is_active = FALSE, deactivated_at = now()",
            world.tenant_a,
            world.bob,
        )
        left = await member_emails(world.conn, world.tenant_a, [world.alice, world.bob])
        assert left == {world.alice: world.email("alice")}
    finally:
        set_identity_directory(counting.inner)
        await world.conn.execute(
            "UPDATE core.tenant_member SET is_active = TRUE, deactivated_at = NULL"
            " WHERE tenant_id = $1 AND user_id = $2",
            world.tenant_a,
            world.bob,
        )
        await world.conn.execute("DELETE FROM core.user_role WHERE user_id = $1", ghost)
        await world.conn.execute("DELETE FROM core.tenant_member WHERE user_id = $1", ghost)
        await world.conn.execute('DELETE FROM core."user" WHERE id = $1', ghost)


# ---------------------------------------------------------------------------
# Invitation acceptance
# ---------------------------------------------------------------------------
async def _invitation(
    world: World,
    email: str,
    *,
    status: str = "pending",
    expires: str = "1 day",
    accepted_by: UUID | None = None,
    preexisting: bool = False,
) -> UUID:
    invitation_id = await world.conn.fetchval(
        "INSERT INTO core.invitation (tenant_id, email, status, expires_at, auth_user_id,"
        " preexisting_auth_user, accepted_at, revoked_at)"
        " VALUES ($1, $2, $3, now() + $4::text::interval, $5, $6,"
        " CASE WHEN $3 = 'accepted' THEN now() END, CASE WHEN $3 = 'revoked' THEN now() END)"
        " RETURNING id",
        world.tenant_a,
        email,
        status,
        expires,
        accepted_by,
        preexisting,
    )
    return UUID(str(invitation_id))


async def test_acceptance_returns_the_tenant_for_a_matching_address(world: World) -> None:
    invitation = await _invitation(world, world.email("bob"))
    assert (
        await check_invitation_acceptance(
            world.conn, invitation, world.bob, world.email("bob").upper()
        )
        == world.tenant_a
    )


async def test_acceptance_refuses_an_unknown_invitation(world: World) -> None:
    with pytest.raises(errors.NotFound):
        await check_invitation_acceptance(world.conn, uuid.uuid4(), world.bob, world.email("bob"))


async def test_acceptance_refuses_another_address(world: World) -> None:
    invitation = await _invitation(world, world.email("bob"))
    with pytest.raises(errors.PermissionDenied, match="different email"):
        await check_invitation_acceptance(world.conn, invitation, world.alice, world.email("alice"))


async def test_acceptance_refuses_a_revoked_invitation(world: World) -> None:
    invitation = await _invitation(world, world.email("bob"), status="revoked")
    with pytest.raises(errors.ValidationError, match="revoked"):
        await check_invitation_acceptance(world.conn, invitation, world.bob, world.email("bob"))


async def test_acceptance_is_idempotent_for_the_same_user_only(world: World) -> None:
    invitation = await _invitation(
        world, world.email("bob"), status="accepted", accepted_by=world.bob
    )
    assert (
        await check_invitation_acceptance(world.conn, invitation, world.bob, world.email("bob"))
        == world.tenant_a
    )
    with pytest.raises(errors.ValidationError, match="already accepted"):
        await check_invitation_acceptance(world.conn, invitation, world.carol, world.email("bob"))


async def test_acceptance_refuses_an_expired_invitation(world: World) -> None:
    past_due = await _invitation(world, world.email("bob"), expires="-1 minute")
    with pytest.raises(errors.ValidationError, match="expired"):
        await check_invitation_acceptance(world.conn, past_due, world.bob, world.email("bob"))
    flagged = await _invitation(world, world.email("carol"), status="expired")
    with pytest.raises(errors.ValidationError, match="expired"):
        await check_invitation_acceptance(world.conn, flagged, world.carol, world.email("carol"))


async def test_acceptance_needs_a_confirmed_address_for_a_preexisting_account(
    world: World,
) -> None:
    invitation = await _invitation(world, world.email("bob"), preexisting=True)
    with pytest.raises(errors.PermissionDenied, match="not confirmed"):
        await check_invitation_acceptance(world.conn, invitation, world.bob, world.email("bob"))
    async with identity_connection(world.conn) as identity:
        await identity.execute(
            'UPDATE identity."user" SET email_verified = true WHERE id = $1', world.bob
        )
    assert (
        await check_invitation_acceptance(world.conn, invitation, world.bob, world.email("bob"))
        == world.tenant_a
    )


async def test_acceptance_of_a_provisioned_account_skips_the_confirmation(world: World) -> None:
    invitation = await _invitation(world, world.email("bob"), preexisting=False)
    assert (
        await check_invitation_acceptance(world.conn, invitation, world.bob, world.email("bob"))
        == world.tenant_a
    )


# ---------------------------------------------------------------------------
# core."user" needs a sign-in user (was the foreign key)
# ---------------------------------------------------------------------------
async def test_a_kernel_user_needs_a_sign_in_user(world: World) -> None:
    register_kernel_guards()
    stranger = uuid.uuid4()
    async with world.conn.transaction():
        with pytest.raises(errors.ValidationError, match="unknown sign-in user"):
            await insert(world.conn, USER, {"id": stranger})
    assert await world.conn.fetchval('SELECT 1 FROM core."user" WHERE id = $1', stranger) is None
    known = uuid.uuid4()
    await create_identity_user(world.conn, known, world.email("dave"))
    try:
        await insert(world.conn, USER, {"id": known})
        assert await world.conn.fetchval('SELECT 1 FROM core."user" WHERE id = $1', known) == 1
    finally:
        await delete_identity_user(world.conn, known)


# ---------------------------------------------------------------------------
# Deleting a person
# ---------------------------------------------------------------------------
async def test_the_stored_answers_go_with_a_deleted_person(world: World) -> None:
    """They hold documents, and no foreign key removes them (issue #412)."""
    for tenant in (world.tenant_a, world.tenant_b):
        for user in (world.alice, world.bob):
            await insert(world.conn, TENANT_MEMBER, {"user_id": user}, tenant_id=tenant)
            await world.conn.execute(
                "INSERT INTO core.idempotency_key"
                " (tenant_id, user_id, key, fingerprint, status_code, response_body, records)"
                " VALUES ($1, $2, 'order-1', 'x', 201, '{}', '{}')",
                tenant,
                user,
            )
    await delete(world.conn, USER, world.alice)
    left = await world.conn.fetch(
        "SELECT user_id FROM core.idempotency_key WHERE tenant_id = ANY($1::uuid[])",
        [world.tenant_a, world.tenant_b],
    )
    assert [row["user_id"] for row in left] == [world.bob, world.bob]
