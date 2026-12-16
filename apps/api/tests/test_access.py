"""Role and access management endpoints (issue #92, slice 2).

Runs against the branch-local database with per-module tenants; everything
seeded is deleted afterwards. Covers roles (CRUD, standard protection,
desk access), role profiles (bundle sync, member counts, last-admin
guard), module profiles, User Permissions (CRUD, bulk, scope checks),
the rights matrix (module vs override, ceiling, reset), tenant isolation,
the admin gate, and audit rows for every change.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import asyncpg
import httpx
import pytest
import pytest_asyncio
from erp_api.main import create_app
from erp_core.data import WriteEvent, insert, write_hooks
from erp_core.db import close_pool
from erp_core.deps import RequestContext, get_request_context
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.tables import ROLE, ROLE_PROFILE, TENANT, USER, USER_ROLE
from erp_core.testing import create_identity_user, delete_identity_user
from fastapi import FastAPI

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")
pytestmark = pytest.mark.db

ENTITY = "core.Company"


async def _make_tenant(admin: asyncpg.Connection, tag: str) -> dict[str, Any]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    await create_identity_user(admin, user_id, f"acc92-admin-{tag}-{user_id.hex}@test.example")
    # Through the write layer, like the platform: the kernel hooks seed the
    # standard roles and the membership row.
    await insert(
        admin,
        TENANT,
        {"id": tenant_id, "name": f"Access92 {tag}", "slug": f"acc92-{tag}-{tenant_id.hex[:12]}"},
    )
    await insert(admin, USER, {"id": user_id, "active_tenant_id": tenant_id})
    role = await insert(admin, ROLE, {"name": "Tenant Admin"}, tenant_id=tenant_id)
    await insert(admin, USER_ROLE, {"user_id": user_id, "role_id": role["id"]}, tenant_id=tenant_id)
    return {"tenant_id": tenant_id, "user_id": user_id}


async def _add_user(admin: asyncpg.Connection, tenant_id: UUID, tag: str) -> dict[str, UUID]:
    user_id = uuid.uuid4()
    await create_identity_user(admin, user_id, f"acc92-user-{tag}-{user_id.hex}@test.example")
    await insert(admin, USER, {"id": user_id, "active_tenant_id": tenant_id})
    # Every member holds at least one role: the request membership check
    # rejects role-less users before the admin gate runs (401, not 403).
    role = await insert(admin, ROLE, {"name": "Some Role"}, tenant_id=tenant_id)
    await insert(admin, USER_ROLE, {"user_id": user_id, "role_id": role["id"]}, tenant_id=tenant_id)
    return {"tenant_id": tenant_id, "user_id": user_id}


@pytest_asyncio.fixture
async def acc_seed() -> AsyncIterator[dict[str, Any]]:
    """One tenant with an admin, a member, and an outsider tenant."""
    admin = await asyncpg.connect(ADMIN_DSN)
    member = await _make_tenant(admin, "shop")
    tenant_id = member["tenant_id"]
    plain = await _add_user(admin, tenant_id, "plain")
    outsider = await _make_tenant(admin, "stranger")
    try:
        yield {"member": member, "plain": plain, "outsider": outsider, "admin": admin}
    finally:
        try:
            await admin.execute("SET session_replication_role = 'replica'")
            try:
                for tid in (tenant_id, outsider["tenant_id"]):
                    await admin.execute("DELETE FROM meta.customization WHERE tenant_id = $1", tid)
                    await admin.execute(
                        "DELETE FROM core.user_permission WHERE tenant_id = $1", tid
                    )
                    await admin.execute(
                        "DELETE FROM core.user_module_profile WHERE tenant_id = $1", tid
                    )
                    await admin.execute("DELETE FROM core.module_profile WHERE tenant_id = $1", tid)
                    await admin.execute(
                        "DELETE FROM core.user_role_profile WHERE tenant_id = $1", tid
                    )
                    await admin.execute(
                        "DELETE FROM core.role_profile_role WHERE tenant_id = $1", tid
                    )
                    await admin.execute("DELETE FROM core.role_profile WHERE tenant_id = $1", tid)
                    await admin.execute("DELETE FROM core.user_role WHERE tenant_id = $1", tid)
                    await admin.execute("DELETE FROM core.role WHERE tenant_id = $1", tid)
                    await admin.execute("DELETE FROM core.naming_counter WHERE tenant_id = $1", tid)
                    await admin.execute("DELETE FROM audit.change_log WHERE tenant_id = $1", tid)
                    await admin.execute("DELETE FROM events.outbox WHERE tenant_id = $1", tid)
                    await admin.execute("DELETE FROM meta.tenant_module WHERE tenant_id = $1", tid)
                for uid in (
                    member["user_id"],
                    plain["user_id"],
                    outsider["user_id"],
                ):
                    await admin.execute('DELETE FROM core."user" WHERE id = $1', uid)
                for tid in (tenant_id, outsider["tenant_id"]):
                    await admin.execute("DELETE FROM core.tenant WHERE id = $1", tid)
                for uid in (
                    member["user_id"],
                    plain["user_id"],
                    outsider["user_id"],
                ):
                    await delete_identity_user(admin, uid)
            finally:
                await admin.execute("RESET session_replication_role")
        finally:
            invalidate_all_cached()
            await admin.close()


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
    yield
    await close_pool()


def _app_for(member: dict[str, Any], roles: tuple[str, ...]) -> FastAPI:
    app = create_app()

    def _override() -> RequestContext:
        return RequestContext(
            user_id=str(member["user_id"]),
            tenant_id=str(member["tenant_id"]),
            roles=roles,
            platform_admin=False,
            principal_type="user",
            scopes=(),
        )

    app.dependency_overrides[get_request_context] = _override
    return app


async def _request(app: FastAPI, method: str, path: str, **kwargs: Any) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.request(method, path, **kwargs)


async def test_roles_list_shows_standards_and_counts(acc_seed: dict[str, Any]) -> None:
    """Seeded standards are marked; the stranger's tenant stays invisible."""
    admin_app = _app_for(acc_seed["member"], ("Tenant Admin",))
    response = await _request(admin_app, "GET", "/api/v1/access/roles")
    assert response.status_code == 200, response.text
    names = {row["name"]: row for row in response.json()}
    assert names["Tenant Admin"]["member_count"] == 1
    assert names["Tenant Admin"]["standard"] is True
    assert names["Administrator"]["standard"] is True
    assert names["System Manager"]["standard"] is True
    assert names["Tenant Admin"]["desk_access"] is True

    outsider_app = _app_for(acc_seed["outsider"], ("Tenant Admin",))
    foreign = await _request(outsider_app, "GET", "/api/v1/access/roles")
    assert foreign.status_code == 200, foreign.text
    assert "Tenant Admin" in {row["name"] for row in foreign.json()}
    assert all(row["member_count"] <= 1 for row in foreign.json())


async def test_roles_require_admin(acc_seed: dict[str, Any]) -> None:
    """A user without an admin role gets 403 on every access route."""
    plain_app = _app_for(acc_seed["plain"], ("Some Role",))
    for method, path in [
        ("GET", "/api/v1/access/roles"),
        ("GET", "/api/v1/access/role-profiles"),
        ("GET", "/api/v1/access/module-profiles"),
        ("GET", "/api/v1/access/user-permissions"),
        ("GET", "/api/v1/access/matrix?entity=core.Company"),
        ("GET", "/api/v1/access/users"),
    ]:
        response = await _request(plain_app, method, path)
        assert response.status_code == 403, (method, path, response.text)
    # Body validation runs before the admin gate, so the write check
    # carries a valid body.
    denied = await _request(plain_app, "POST", "/api/v1/access/roles", json={"name": "Nope"})
    assert denied.status_code == 403, denied.text


async def test_roles_crud_and_guards(acc_seed: dict[str, Any]) -> None:
    """Create/rename/delete custom roles; standards are protected."""
    admin_app = _app_for(acc_seed["member"], ("Tenant Admin",))
    created = await _request(
        admin_app,
        "POST",
        "/api/v1/access/roles",
        json={"name": "Warehouse Staff", "description": "Moves boxes", "desk_access": False},
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["standard"] is False
    assert body["desk_access"] is False
    assert body["member_count"] == 0
    role_id = body["id"]

    duplicate = await _request(
        admin_app, "POST", "/api/v1/access/roles", json={"name": "Warehouse Staff"}
    )
    assert duplicate.status_code == 400, duplicate.text
    reserved = await _request(
        admin_app, "POST", "/api/v1/access/roles", json={"name": "Administrator"}
    )
    assert reserved.status_code == 400, reserved.text

    renamed = await _request(
        admin_app, "PATCH", f"/api/v1/access/roles/{role_id}", json={"name": "Warehouse Crew"}
    )
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["name"] == "Warehouse Crew"

    admin_row = await _request(admin_app, "GET", "/api/v1/access/roles")
    admin_id = next(row["id"] for row in admin_row.json() if row["name"] == "Administrator")
    rename_standard = await _request(
        admin_app, "PATCH", f"/api/v1/access/roles/{admin_id}", json={"name": "Root"}
    )
    assert rename_standard.status_code == 400, rename_standard.text
    # Desk access on a standard role stays editable, the name does not.
    desk = await _request(
        admin_app, "PATCH", f"/api/v1/access/roles/{admin_id}", json={"desk_access": False}
    )
    assert desk.status_code == 200, desk.text
    assert desk.json()["desk_access"] is False

    delete_standard = await _request(admin_app, "DELETE", f"/api/v1/access/roles/{admin_id}")
    assert delete_standard.status_code == 400, delete_standard.text
    deleted = await _request(admin_app, "DELETE", f"/api/v1/access/roles/{role_id}")
    assert deleted.status_code == 204, deleted.text
    missing = await _request(admin_app, "DELETE", f"/api/v1/access/roles/{role_id}")
    assert missing.status_code == 404, missing.text

    audit: asyncpg.Connection = acc_seed["admin"]
    count = await audit.fetchval(
        "SELECT count(*) FROM audit.change_log WHERE tenant_id = $1 AND entity = 'core.role'",
        acc_seed["member"]["tenant_id"],
    )
    assert count is not None
    assert count >= 2


async def test_role_profile_bundle_sync(acc_seed: dict[str, Any]) -> None:
    """Changing a profile's bundle re-syncs every assigned user's roles."""
    admin_app = _app_for(acc_seed["member"], ("Tenant Admin",))
    admin: asyncpg.Connection = acc_seed["admin"]
    tenant_id = acc_seed["member"]["tenant_id"]
    plain_id = acc_seed["plain"]["user_id"]

    staff = await _request(admin_app, "POST", "/api/v1/access/roles", json={"name": "Sync Staff"})
    assert staff.status_code == 201, staff.text
    lead = await _request(admin_app, "POST", "/api/v1/access/roles", json={"name": "Sync Lead"})
    assert lead.status_code == 201, lead.text

    profile = await _request(
        admin_app,
        "POST",
        "/api/v1/access/role-profiles",
        json={"name": "Warehouse", "roles": ["Sync Staff"]},
    )
    assert profile.status_code == 201, profile.text
    assert profile.json()["member_count"] == 0
    profile_id = profile.json()["id"]

    assigned = await _request(
        admin_app,
        "POST",
        f"/api/v1/access/role-profiles/{profile_id}/members",
        json={"user_id": str(plain_id)},
    )
    assert assigned.status_code == 201, assigned.text
    held = {
        row["name"]
        for row in await admin.fetch(
            "SELECT r.name AS name FROM core.user_role ur"
            " JOIN core.role r ON r.id = ur.role_id"
            " WHERE ur.tenant_id = $1 AND ur.user_id = $2",
            tenant_id,
            plain_id,
        )
    }
    assert "Sync Staff" in held

    detail = await _request(admin_app, "GET", f"/api/v1/access/role-profiles/{profile_id}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["member_count"] == 1

    updated = await _request(
        admin_app,
        "PATCH",
        f"/api/v1/access/role-profiles/{profile_id}",
        json={"roles": ["Sync Lead"]},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["roles"] == ["Sync Lead"]
    held_after = {
        row["name"]
        for row in await admin.fetch(
            "SELECT r.name AS name FROM core.user_role ur"
            " JOIN core.role r ON r.id = ur.role_id"
            " WHERE ur.tenant_id = $1 AND ur.user_id = $2",
            tenant_id,
            plain_id,
        )
    }
    assert "Sync Lead" in held_after
    assert "Sync Staff" not in held_after

    removed = await _request(
        admin_app, "DELETE", f"/api/v1/access/role-profiles/{profile_id}/members/{plain_id}"
    )
    assert removed.status_code == 204, removed.text
    held_gone = await admin.fetch(
        "SELECT 1 FROM core.user_role ur JOIN core.role r ON r.id = ur.role_id"
        " WHERE ur.tenant_id = $1 AND ur.user_id = $2 AND r.name = 'Sync Lead'",
        tenant_id,
        plain_id,
    )
    assert held_gone == []


async def test_role_profile_last_admin_guard(acc_seed: dict[str, Any]) -> None:
    """Unassigning the only Administrator's profile grant is a 400."""
    admin_app = _app_for(acc_seed["member"], ("Tenant Admin",))
    admin: asyncpg.Connection = acc_seed["admin"]
    tenant_id = acc_seed["member"]["tenant_id"]
    admin_id = acc_seed["member"]["user_id"]

    profile = await _request(
        admin_app,
        "POST",
        "/api/v1/access/role-profiles",
        json={"name": "Chiefs", "roles": ["Administrator"]},
    )
    assert profile.status_code == 201, profile.text
    profile_id = profile.json()["id"]
    assigned = await _request(
        admin_app,
        "POST",
        f"/api/v1/access/role-profiles/{profile_id}/members",
        json={"user_id": str(admin_id)},
    )
    assert assigned.status_code == 201, assigned.text

    blocked = await _request(
        admin_app, "DELETE", f"/api/v1/access/role-profiles/{profile_id}/members/{admin_id}"
    )
    assert blocked.status_code == 400, blocked.text

    plain_id = acc_seed["plain"]["user_id"]
    admin_role = await admin.fetchval(
        "SELECT id FROM core.role WHERE tenant_id = $1 AND name = 'Administrator'", tenant_id
    )
    await admin.execute(
        "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
        tenant_id,
        plain_id,
        admin_role,
    )
    try:
        allowed = await _request(
            admin_app, "DELETE", f"/api/v1/access/role-profiles/{profile_id}/members/{admin_id}"
        )
        assert allowed.status_code == 204, allowed.text
    finally:
        await admin.execute(
            "DELETE FROM core.user_role WHERE tenant_id = $1 AND user_id = $2 AND role_id = $3",
            tenant_id,
            plain_id,
            admin_role,
        )


async def test_deleting_the_last_admin_profile_is_a_400(acc_seed: dict[str, Any]) -> None:
    """Deleting a profile cascades its grants: the kernel guard keeps the last admin."""
    admin_app = _app_for(acc_seed["member"], ("Tenant Admin",))
    admin: asyncpg.Connection = acc_seed["admin"]
    tenant_id = acc_seed["member"]["tenant_id"]
    profile = await _request(
        admin_app,
        "POST",
        "/api/v1/access/role-profiles",
        json={"name": "Owners", "roles": ["Administrator"]},
    )
    assert profile.status_code == 201, profile.text
    profile_id = profile.json()["id"]
    assigned = await _request(
        admin_app,
        "POST",
        f"/api/v1/access/role-profiles/{profile_id}/members",
        json={"user_id": str(acc_seed["member"]["user_id"])},
    )
    assert assigned.status_code == 201, assigned.text

    blocked = await _request(admin_app, "DELETE", f"/api/v1/access/role-profiles/{profile_id}")
    assert blocked.status_code == 400, blocked.text
    assert blocked.json()["detail"] == (
        "The last administrator cannot be deactivated, removed or demoted"
    )

    admin_role = await admin.fetchval(
        "SELECT id FROM core.role WHERE tenant_id = $1 AND name = 'Administrator'", tenant_id
    )
    await insert(
        admin,
        USER_ROLE,
        {"user_id": acc_seed["plain"]["user_id"], "role_id": admin_role},
        tenant_id=tenant_id,
    )
    allowed = await _request(admin_app, "DELETE", f"/api/v1/access/role-profiles/{profile_id}")
    assert allowed.status_code == 204, allowed.text


async def test_resaving_the_last_admin_profile_keeps_its_grants(
    acc_seed: dict[str, Any],
) -> None:
    """PATCH of a bundle that keeps Administrator changes only the difference."""
    admin_app = _app_for(acc_seed["member"], ("Tenant Admin",))
    profile = await _request(
        admin_app,
        "POST",
        "/api/v1/access/role-profiles",
        json={"name": "Keepers", "roles": ["Administrator"]},
    )
    assert profile.status_code == 201, profile.text
    profile_id = profile.json()["id"]
    member_id = acc_seed["member"]["user_id"]
    assigned = await _request(
        admin_app,
        "POST",
        f"/api/v1/access/role-profiles/{profile_id}/members",
        json={"user_id": str(member_id)},
    )
    assert assigned.status_code == 201, assigned.text
    for roles in (["Administrator", "Some Role"], ["Administrator"]):
        patched = await _request(
            admin_app,
            "PATCH",
            f"/api/v1/access/role-profiles/{profile_id}",
            json={"roles": roles},
        )
        assert patched.status_code == 200, patched.text
        assert sorted(patched.json()["roles"]) == sorted(roles)
    dropped = await _request(
        admin_app, "PATCH", f"/api/v1/access/role-profiles/{profile_id}", json={"roles": []}
    )
    assert dropped.status_code == 400, dropped.text


async def test_unassign_takes_the_admin_lock_first(acc_seed: dict[str, Any]) -> None:
    """Profile delete (paused after its guard took the admin lock) ‖ unassign: no deadlock.

    The profile bundles Administrator; a second active Administrator lets the
    delete pass its guard. Without the unassign route's lock-first call, the
    unassign held the assignment row and waited for the admin lock, while the
    delete held the lock and waited for the row (its cascade): a deadlock.
    """
    admin_app = _app_for(acc_seed["member"], ("Tenant Admin",))
    admin: asyncpg.Connection = acc_seed["admin"]
    tenant_id = acc_seed["member"]["tenant_id"]
    admin_role = await admin.fetchval(
        "SELECT id FROM core.role WHERE tenant_id = $1 AND name = 'Administrator'", tenant_id
    )
    await insert(
        admin,
        USER_ROLE,
        {"user_id": acc_seed["member"]["user_id"], "role_id": admin_role},
        tenant_id=tenant_id,
    )
    profile = await _request(
        admin_app,
        "POST",
        "/api/v1/access/role-profiles",
        json={"name": "Racers", "roles": ["Administrator"]},
    )
    assert profile.status_code == 201, profile.text
    profile_id = profile.json()["id"]
    plain_id = acc_seed["plain"]["user_id"]
    assigned = await _request(
        admin_app,
        "POST",
        f"/api/v1/access/role-profiles/{profile_id}/members",
        json={"user_id": str(plain_id)},
    )
    assert assigned.status_code == 201, assigned.text

    fired = False

    async def pause(event: WriteEvent) -> None:
        nonlocal fired
        if event.op == "delete" and not fired:
            fired = True
            await asyncio.sleep(0.5)

    async def unassign_later() -> Any:
        await asyncio.sleep(0.15)
        return await _request(
            admin_app, "DELETE", f"/api/v1/access/role-profiles/{profile_id}/members/{plain_id}"
        )

    # Registered after the kernel guard: the pause runs with the admin lock held.
    registration = write_hooks.register(ROLE_PROFILE, pause, when="before")
    try:
        deleted, unassigned = await asyncio.gather(
            _request(admin_app, "DELETE", f"/api/v1/access/role-profiles/{profile_id}"),
            unassign_later(),
        )
    finally:
        registration.remove()
    assert deleted.status_code == 204, deleted.text
    assert unassigned.status_code == 404, unassigned.text


async def test_module_profiles_crud(acc_seed: dict[str, Any]) -> None:
    """Blocked-module bundles round-trip; foreign profiles 404."""
    admin_app = _app_for(acc_seed["member"], ("Tenant Admin",))
    created = await _request(
        admin_app,
        "POST",
        "/api/v1/access/module-profiles",
        json={"name": "Counter", "blocked_modules": ["accounting"]},
    )
    assert created.status_code == 201, created.text
    assert created.json()["blocked_modules"] == ["accounting"]
    profile_id = created.json()["id"]

    bad = await _request(
        admin_app,
        "POST",
        "/api/v1/access/module-profiles",
        json={"name": "Bad", "blocked_modules": ["Nope!"]},
    )
    assert bad.status_code == 400, bad.text

    plain_id = acc_seed["plain"]["user_id"]
    assigned = await _request(
        admin_app,
        "POST",
        f"/api/v1/access/module-profiles/{profile_id}/members",
        json={"user_id": str(plain_id)},
    )
    assert assigned.status_code == 201, assigned.text
    detail = await _request(admin_app, "GET", f"/api/v1/access/module-profiles/{profile_id}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["member_count"] == 1

    updated = await _request(
        admin_app,
        "PATCH",
        f"/api/v1/access/module-profiles/{profile_id}",
        json={"blocked_modules": ["accounting", "crm"]},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["blocked_modules"] == ["accounting", "crm"]

    outsider_app = _app_for(acc_seed["outsider"], ("Tenant Admin",))
    foreign = await _request(outsider_app, "GET", f"/api/v1/access/module-profiles/{profile_id}")
    assert foreign.status_code == 404, foreign.text

    removed = await _request(
        admin_app, "DELETE", f"/api/v1/access/module-profiles/{profile_id}/members/{plain_id}"
    )
    assert removed.status_code == 204, removed.text
    deleted = await _request(admin_app, "DELETE", f"/api/v1/access/module-profiles/{profile_id}")
    assert deleted.status_code == 204, deleted.text


async def test_user_permissions_crud_and_bulk(acc_seed: dict[str, Any]) -> None:
    """Per-user restrictions round-trip; bulk assigns to many users."""
    admin_app = _app_for(acc_seed["member"], ("Tenant Admin",))
    plain_id = acc_seed["plain"]["user_id"]
    company = await _request(
        admin_app, "POST", f"/api/v1/resource/{ENTITY}", json={"company_name": "Acme UP"}
    )
    assert company.status_code == 201, company.text
    company_id = company.json()["id"]

    created = await _request(
        admin_app,
        "POST",
        "/api/v1/access/user-permissions",
        json={
            "user_id": str(plain_id),
            "entity_key": ENTITY,
            "value": company_id,
            "is_default": True,
        },
    )
    assert created.status_code == 201, created.text
    assert created.json()["is_default"] is True
    permission_id = created.json()["id"]

    listed = await _request(
        admin_app, "GET", "/api/v1/access/user-permissions", params={"user_id": str(plain_id)}
    )
    assert listed.status_code == 200, listed.text
    assert [row["id"] for row in listed.json()] == [permission_id]

    stranger = await _request(
        admin_app,
        "POST",
        "/api/v1/access/user-permissions",
        json={
            "user_id": str(uuid.uuid4()),
            "entity_key": ENTITY,
            "value": company_id,
        },
    )
    assert stranger.status_code == 400, stranger.text
    unknown_entity = await _request(
        admin_app,
        "POST",
        "/api/v1/access/user-permissions",
        json={"user_id": str(plain_id), "entity_key": "nope.Nope", "value": company_id},
    )
    assert unknown_entity.status_code == 404, unknown_entity.text

    second = await _request(
        admin_app,
        "POST",
        "/api/v1/access/user-permissions/bulk",
        json={
            "user_ids": [str(plain_id), str(acc_seed["member"]["user_id"])],
            "entity_key": ENTITY,
            "value": company_id,
            "is_default": True,
        },
    )
    assert second.status_code == 200, second.text
    assert second.json()["created"] + second.json()["updated"] == 2
    # A new default clears the old one: one default per user and entity.
    admin: asyncpg.Connection = acc_seed["admin"]
    defaults = await admin.fetchval(
        "SELECT count(*) FROM core.user_permission"
        " WHERE tenant_id = $1 AND user_id = $2 AND entity_key = $3 AND is_default",
        acc_seed["member"]["tenant_id"],
        plain_id,
        ENTITY,
    )
    assert defaults == 1

    deleted = await _request(
        admin_app, "DELETE", f"/api/v1/access/user-permissions/{permission_id}"
    )
    # The bulk call re-saved the same (user, entity, value) row, so the id
    # may have been reused by the upsert; accept gone or already-replaced.
    assert deleted.status_code in (204, 404), deleted.text

    outsider_app = _app_for(acc_seed["outsider"], ("Tenant Admin",))
    foreign = await _request(
        outsider_app, "GET", "/api/v1/access/user-permissions", params={"user_id": str(plain_id)}
    )
    assert foreign.status_code == 400, foreign.text


async def test_matrix_module_default_and_override(acc_seed: dict[str, Any]) -> None:
    """The matrix shows module grants; saving tightens, ceiling rejects."""
    admin_app = _app_for(acc_seed["member"], ("Tenant Admin",))

    matrix = await _request(admin_app, "GET", "/api/v1/access/matrix", params={"entity": ENTITY})
    assert matrix.status_code == 200, matrix.text
    body = matrix.json()
    assert body["entity"] == ENTITY
    assert "delete" in body["rights"]
    assert len(body["rights"]) == 14
    cell = next(
        item for item in body["cells"] if item["role"] == "Tenant Admin" and item["permlevel"] == 0
    )
    assert cell["module"] is not None
    assert cell["module"]["read"] is True
    assert cell["tenant"] is None
    assert cell["effective"]["delete"] is True

    above = await _request(
        admin_app,
        "PUT",
        "/api/v1/access/matrix/cells",
        json={
            "entity": ENTITY,
            "role": "Tenant Admin",
            "permlevel": 0,
            "if_owner": False,
            "rights": {**cell["module"], "amend": True},
        },
    )
    assert above.status_code == 400, above.text
    assert "amend" in above.text

    tightened = {**cell["module"], "delete": False}
    saved = await _request(
        admin_app,
        "PUT",
        "/api/v1/access/matrix/cells",
        json={
            "entity": ENTITY,
            "role": "Tenant Admin",
            "permlevel": 0,
            "if_owner": False,
            "rights": tightened,
        },
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["reset"] is False

    reloaded = await _request(admin_app, "GET", "/api/v1/access/matrix", params={"entity": ENTITY})
    after = next(
        item
        for item in reloaded.json()["cells"]
        if item["role"] == "Tenant Admin" and item["permlevel"] == 0
    )
    assert after["tenant"] == tightened
    assert after["effective"]["delete"] is False
    assert after["effective"]["read"] is True

    reset = await _request(
        admin_app,
        "DELETE",
        "/api/v1/access/matrix/cells",
        params={"entity": ENTITY, "role": "Tenant Admin", "permlevel": 0},
    )
    assert reset.status_code == 200, reset.text
    missing = await _request(
        admin_app,
        "DELETE",
        "/api/v1/access/matrix/cells",
        params={"entity": ENTITY, "role": "Tenant Admin", "permlevel": 0},
    )
    assert missing.status_code == 404, missing.text
    unknown = await _request(
        admin_app, "GET", "/api/v1/access/matrix", params={"entity": "nope.Nope"}
    )
    assert unknown.status_code == 404, unknown.text


async def test_users_list_labels_and_roles(acc_seed: dict[str, Any]) -> None:
    """Tenant members list with roles; other tenants resolve nothing."""
    admin_app = _app_for(acc_seed["member"], ("Tenant Admin",))
    response = await _request(admin_app, "GET", "/api/v1/access/users")
    assert response.status_code == 200, response.text
    by_id = {row["id"]: row for row in response.json()["items"]}
    assert "Tenant Admin" in by_id[str(acc_seed["member"]["user_id"])]["roles"]
    assert by_id[str(acc_seed["plain"]["user_id"])]["roles"] == ["Some Role"]
    assert all(row["label"] for row in response.json()["items"])

    filtered = await _request(admin_app, "GET", "/api/v1/access/users", params={"q": "zzz-nope"})
    assert filtered.status_code == 200, filtered.text
    assert filtered.json()["items"] == []
