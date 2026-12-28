"""Membership lookups formerly done by SQL security-definer functions (issue #362).

- ``core.my_default_company`` is now a join in :func:`erp_core.db.list_user_tenants`:
  the caller's default company comes back only while it is a live company of
  the same tenant; a soft-deleted or another tenant's company reads as none.
- ``core.my_pending_invitations`` is now
  :mod:`erp_core.kernel.invitations`: only pending, unexpired invitations for
  the address (case-insensitive), in every tenant, with role names from the
  invitation's own tenant.

Each test fails when its rule is removed.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from uuid import UUID

import asyncpg
import pytest
from erp_core import db, errors
from erp_core.kernel.invitations import (
    check_invitation_acceptance,
    count_pending_invitations,
    pending_invitations,
)
from erp_core.testing import create_identity_user, delete_identity_user
from erp_core.testing.queries import logged_queries

pytestmark = pytest.mark.db


def _database_url() -> str:
    return os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")


@dataclass
class World:
    conn: asyncpg.Connection
    user: UUID
    email: str
    tenant_a: UUID
    tenant_b: UUID
    role_a: UUID
    role_b: UUID


@pytest.fixture
async def world() -> AsyncIterator[World]:
    try:
        conn = await asyncpg.connect(_database_url())
    except (OSError, asyncpg.PostgresError) as exc:
        pytest.skip(f"no live database: {exc}")
    suffix = uuid.uuid4().hex[:8]
    user, tenant_a, tenant_b = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    role_a, role_b = uuid.uuid4(), uuid.uuid4()
    email = f"lookup-{suffix}@example.com"
    await create_identity_user(conn, user, email)
    await conn.execute(
        "insert into core.tenant (id, name, slug)"
        " values ($1, 'Lookup A', $2), ($3, 'Lookup B', $4)",
        tenant_a,
        f"lookup-a-{suffix}",
        tenant_b,
        f"lookup-b-{suffix}",
    )
    await conn.execute('insert into core."user" (id) values ($1)', user)
    await conn.execute(
        "insert into core.role (id, tenant_id, name) values ($1, $2, 'Clerk'), ($3, $4, 'Viewer')",
        role_a,
        tenant_a,
        role_b,
        tenant_b,
    )
    try:
        yield World(conn, user, email, tenant_a, tenant_b, role_a, role_b)
    finally:
        await db.close_pool()
        await conn.execute(
            "delete from core.tenant where id = any($1::uuid[])", [tenant_a, tenant_b]
        )
        await delete_identity_user(conn, user)
        await conn.close()


async def _company(conn: asyncpg.Connection, tenant: UUID, name: str) -> UUID:
    company = uuid.uuid4()
    await conn.execute(
        "insert into core.company (id, tenant_id, name, company_name) values ($1, $2, $3, $3)",
        company,
        tenant,
        name,
    )
    return company


async def _member(w: World, tenant: UUID, role: UUID, company: UUID | None) -> None:
    await w.conn.execute(
        "insert into core.user_role (tenant_id, user_id, role_id) values ($1, $2, $3)",
        tenant,
        w.user,
        role,
    )
    await w.conn.execute(
        "insert into core.tenant_member (tenant_id, user_id, default_company_id)"
        " values ($1, $2, $3)",
        tenant,
        w.user,
        company,
    )


async def _defaults(w: World) -> dict[UUID, UUID | None]:
    rows = await db.list_user_tenants(w.user)
    return {row["id"]: row["default_company_id"] for row in rows}


# ---------------------------------------------------------------------------
# Default company (formerly core.my_default_company)
# ---------------------------------------------------------------------------
async def test_default_company_is_the_own_live_company(world: World) -> None:
    company = await _company(world.conn, world.tenant_a, f"co-{uuid.uuid4().hex[:6]}")
    await _member(world, world.tenant_a, world.role_a, company)
    assert await _defaults(world) == {world.tenant_a: company}


async def test_soft_deleted_default_company_reads_as_none(world: World) -> None:
    company = await _company(world.conn, world.tenant_a, f"co-{uuid.uuid4().hex[:6]}")
    await _member(world, world.tenant_a, world.role_a, company)
    await world.conn.execute("update core.company set deleted_at = now() where id = $1", company)
    assert await _defaults(world) == {world.tenant_a: None}


async def test_another_tenants_company_reads_as_none(world: World) -> None:
    foreign = await _company(world.conn, world.tenant_b, f"co-{uuid.uuid4().hex[:6]}")
    await _member(world, world.tenant_a, world.role_a, foreign)
    assert await _defaults(world) == {world.tenant_a: None}


# ---------------------------------------------------------------------------
# Pending invitations (formerly core.my_pending_invitations)
# ---------------------------------------------------------------------------
async def _invite(
    w: World, tenant: UUID, roles: list[UUID], *, email: str | None = None, **extra: object
) -> UUID:
    invitation = uuid.uuid4()
    columns = ["id", "tenant_id", "email", "role_ids", *extra]
    values = [invitation, tenant, email or w.email, roles, *extra.values()]
    placeholders = ", ".join(f"${n}" for n in range(1, len(values) + 1))
    await w.conn.execute(
        f"insert into core.invitation ({', '.join(columns)}) values ({placeholders})",  # noqa: S608
        *values,
    )
    return invitation


async def test_pending_invitations_from_every_tenant(world: World) -> None:
    first = await _invite(world, world.tenant_a, [world.role_a])
    second = await _invite(world, world.tenant_b, [world.role_b], email=world.email.upper())
    rows = await pending_invitations(world.conn, world.email)
    assert {row["invitation_id"] for row in rows} == {first, second}
    by_id = {row["invitation_id"]: row for row in rows}
    assert by_id[first]["tenant_name"] == "Lookup A"
    assert by_id[first]["roles"] == ["Clerk"]
    assert by_id[second]["roles"] == ["Viewer"]
    assert await count_pending_invitations(world.conn, world.email.upper()) == 2


async def test_expired_revoked_and_accepted_invitations_are_not_pending(world: World) -> None:
    await _invite(world, world.tenant_a, [], expires_at=_past())
    await _invite(world, world.tenant_b, [], status="revoked", revoked_at=_past())
    assert await pending_invitations(world.conn, world.email) == []
    assert await count_pending_invitations(world.conn, world.email) == 0
    await world.conn.execute("delete from core.invitation where email = $1", world.email)
    await _invite(world, world.tenant_a, [], status="accepted", accepted_at=_past())
    assert await count_pending_invitations(world.conn, world.email) == 0


async def test_other_addresses_are_not_listed(world: World) -> None:
    await _invite(world, world.tenant_a, [], email=f"other-{world.email}")
    assert await pending_invitations(world.conn, world.email) == []


async def test_role_names_come_from_the_invitations_own_tenant(world: World) -> None:
    # A role id of another tenant in role_ids never shows up.
    await _invite(world, world.tenant_a, [world.role_a, world.role_b])
    rows = await pending_invitations(world.conn, world.email)
    assert [row["roles"] for row in rows] == [["Clerk"]]


def _past() -> object:
    from datetime import UTC, datetime, timedelta

    return datetime.now(UTC) - timedelta(days=1)


# ---------------------------------------------------------------------------
# The check of every request (issue #397)
# ---------------------------------------------------------------------------
async def _check(w: World) -> int:
    """Run the check; how many statements it took."""
    async with logged_queries(w.conn) as queries:
        await db.require_open_membership(w.conn, tenant_id=w.tenant_a, user_id=w.user)
    return len(queries)


async def test_membership_and_tenant_are_one_question(world: World) -> None:
    await _member(world, world.tenant_a, world.role_a, None)
    assert await _check(world) == 1

    await world.conn.execute(
        "update core.tenant set status = 'suspended' where id = $1", world.tenant_a
    )
    with pytest.raises(errors.TenantSuspendedError):
        await _check(world)
    await world.conn.execute(
        "update core.tenant_member set is_active = false, deactivated_at = now()"
        " where tenant_id = $1 and user_id = $2",
        world.tenant_a,
        world.user,
    )
    # Somebody who does not belong there any more learns nothing about the tenant.
    with pytest.raises(db.MembershipRevokedError):
        await _check(world)


async def test_a_suspended_tenants_invitations_lead_nowhere(world: World) -> None:
    invitation = await _invite(world, world.tenant_a, [world.role_a])
    await world.conn.execute(
        "update core.tenant set status = 'suspended' where id = $1", world.tenant_a
    )
    assert await pending_invitations(world.conn, world.email) == []
    with pytest.raises(errors.TenantSuspendedError):
        await check_invitation_acceptance(
            world.conn, invitation_id=invitation, user_id=world.user, email=world.email
        )
    # Somebody else's address is told only that.
    with pytest.raises(errors.PermissionDenied, match="different email"):
        await check_invitation_acceptance(
            world.conn, invitation_id=invitation, user_id=world.user, email="x@example.com"
        )
