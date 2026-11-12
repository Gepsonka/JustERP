"""Tests for POST /api/v1/session/switch-tenant and the transaction dependency.

Integration tests against the shared local database (no resets): every test
seeds its own tenants/user under unique ids and deletes them afterwards.
The JWT layer is stubbed via ``dependency_overrides`` (as in ``test_me.py``);
only the database leg is real.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from uuid import UUID

import asyncpg
import httpx
import pytest
import pytest_asyncio
from erp_api.main import create_app
from erp_core.db import close_pool
from erp_core.deps import (
    CurrentContext,
    RequestContext,
    TransactionContext,
    get_request_context,
)
from fastapi import FastAPI

ADMIN_DSN = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
)

pytestmark = pytest.mark.db


async def _seed_member(admin: asyncpg.Connection, tenant_id: UUID, user_id: UUID) -> None:
    """Give ``user_id`` a role + membership in ``tenant_id`` (admin conn)."""
    role_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, 'Tenant Admin')",
        role_id,
        tenant_id,
    )
    await admin.execute(
        "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
        tenant_id,
        user_id,
        role_id,
    )


async def _seed_tenant(admin: asyncpg.Connection, user_id: UUID, *, active: bool) -> UUID:
    """Seed one tenant (+ core.user row, active only for the first call)."""
    tenant_id = uuid.uuid4()
    slug = f"s5-{tenant_id.hex[:12]}"
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Session5 {slug}",
        slug,
    )
    if active:
        await admin.execute(
            'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)',
            user_id,
            tenant_id,
        )
    await _seed_member(admin, tenant_id, user_id)
    return tenant_id


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
    """Drop the process-wide engine pool after each test.

    The singleton pool is bound to the event loop that created it, and
    pytest-asyncio runs every test on a fresh loop, so a pool leaked from
    one test breaks the next. Closing per test keeps each one isolated.
    """
    yield
    await close_pool()


@pytest_asyncio.fixture
async def session_seed() -> AsyncIterator[dict[str, UUID]]:
    """One user, member of tenants A and B, active in A."""
    admin = await asyncpg.connect(ADMIN_DSN)
    user_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
        user_id,
        f"sess5-{user_id.hex}@test.example",
    )
    tenant_a = await _seed_tenant(admin, user_id, active=True)
    tenant_b = await _seed_tenant(admin, user_id, active=False)
    ids = {"user_id": user_id, "tenant_a": tenant_a, "tenant_b": tenant_b}
    try:
        yield ids
    finally:
        try:
            await admin.execute('DELETE FROM core."user" WHERE id = $1', user_id)
            for tenant_id in (tenant_a, tenant_b):
                await admin.execute("DELETE FROM events.outbox WHERE tenant_id = $1", tenant_id)
                await admin.execute("DELETE FROM core.company WHERE tenant_id = $1", tenant_id)
                await admin.execute("DELETE FROM core.user_role WHERE tenant_id = $1", tenant_id)
                await admin.execute(
                    "DELETE FROM core.service_account WHERE tenant_id = $1", tenant_id
                )
                await admin.execute("DELETE FROM core.role WHERE tenant_id = $1", tenant_id)
                await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
                # Last: audit triggers on company/role/user_role fire during
                # teardown, so their rows are cleaned up here too.
                await admin.execute("DELETE FROM audit.change_log WHERE tenant_id = $1", tenant_id)
            await admin.execute("DELETE FROM auth.users WHERE id = $1", user_id)
        finally:
            await admin.close()


def _ctx_for(ids: dict[str, UUID], *, tenant: str = "tenant_a") -> RequestContext:
    return RequestContext(user_id=str(ids["user_id"]), tenant_id=str(ids[tenant]))


def _authed_app(ctx: RequestContext) -> FastAPI:
    app = create_app()

    def _override() -> RequestContext:
        return ctx

    app.dependency_overrides[get_request_context] = _override
    return app


async def _active_tenant(admin: asyncpg.Connection, user_id: UUID) -> UUID | None:
    raw = await admin.fetchval('SELECT active_tenant_id FROM core."user" WHERE id = $1', user_id)
    return None if raw is None else UUID(str(raw))


async def test_switch_tenant_moves_active_tenant(
    session_seed: dict[str, UUID],
) -> None:
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        app = _authed_app(_ctx_for(session_seed))
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.post(
                "/api/v1/session/switch-tenant",
                json={"tenant_id": str(session_seed["tenant_b"])},
            )

            assert response.status_code == 204
            assert response.content == b""
            assert await _active_tenant(admin, session_seed["user_id"]) == session_seed["tenant_b"]

            # Switching back works the same way.
            back = await client.post(
                "/api/v1/session/switch-tenant",
                json={"tenant_id": str(session_seed["tenant_a"])},
            )
            assert back.status_code == 204
            assert await _active_tenant(admin, session_seed["user_id"]) == session_seed["tenant_a"]

            # Switching to the already-active tenant is a no-op success.
            same = await client.post(
                "/api/v1/session/switch-tenant",
                json={"tenant_id": str(session_seed["tenant_a"])},
            )
            assert same.status_code == 204
    finally:
        await admin.close()


async def test_switch_tenant_rejects_non_member(
    session_seed: dict[str, UUID],
) -> None:
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        stranger = uuid.uuid4()
        app = _authed_app(_ctx_for(session_seed))
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.post(
                "/api/v1/session/switch-tenant", json={"tenant_id": str(stranger)}
            )

            assert response.status_code == 403
            body = response.json()
            assert body["type"] == "forbidden"
            assert body["status"] == 403
            assert body["title"] == "Forbidden"
            assert body["detail"] == "Not a member of the requested tenant"
            assert response.headers["content-type"] == "application/problem+json"
            assert await _active_tenant(admin, session_seed["user_id"]) == session_seed["tenant_a"]
    finally:
        await admin.close()


async def test_switch_tenant_rejects_revoked_member(
    session_seed: dict[str, UUID],
) -> None:
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        # Revoke the B membership: the token (tenant A) is still valid, but
        # the switch to B must fail before expiry (§15.1).
        await admin.execute(
            "DELETE FROM core.user_role WHERE tenant_id = $1 AND user_id = $2",
            session_seed["tenant_b"],
            session_seed["user_id"],
        )
        app = _authed_app(_ctx_for(session_seed))
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.post(
                "/api/v1/session/switch-tenant",
                json={"tenant_id": str(session_seed["tenant_b"])},
            )

            assert response.status_code == 403
            assert await _active_tenant(admin, session_seed["user_id"]) == session_seed["tenant_a"]
    finally:
        await admin.close()


async def test_switch_tenant_rejects_service_accounts(
    session_seed: dict[str, UUID],
) -> None:
    ctx = RequestContext(
        user_id=str(session_seed["user_id"]),
        tenant_id=str(session_seed["tenant_a"]),
        principal_type="service",
        scopes=("stock.read",),
    )
    app = _authed_app(ctx)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/api/v1/session/switch-tenant",
            json={"tenant_id": str(session_seed["tenant_b"])},
        )

    assert response.status_code == 401
    body = response.json()
    assert body["type"] == "unauthorized"
    assert body["status"] == 401
    assert body["title"] == "Sign-in required"
    assert body["detail"] == "Service accounts cannot switch tenants"
    assert response.headers["content-type"] == "application/problem+json"
    assert response.headers["www-authenticate"] == "Bearer"


async def test_switch_tenant_rejects_bad_bodies(
    session_seed: dict[str, UUID],
) -> None:
    app = _authed_app(_ctx_for(session_seed))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        not_a_uuid = await client.post("/api/v1/session/switch-tenant", json={"tenant_id": "nope"})
        assert not_a_uuid.status_code == 422
        assert not_a_uuid.json()["type"] == "validation_error"
        assert not_a_uuid.json()["status"] == 422
        assert not_a_uuid.json()["errors"]
        assert not_a_uuid.headers["content-type"] == "application/problem+json"

        extra_field = await client.post(
            "/api/v1/session/switch-tenant",
            json={"tenant_id": str(session_seed["tenant_b"]), "role": "admin"},
        )
        assert extra_field.status_code == 422
        assert extra_field.json()["type"] == "validation_error"
        assert extra_field.json()["status"] == 422


async def test_switch_tenant_without_token_is_401() -> None:
    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/api/v1/session/switch-tenant",
            json={"tenant_id": str(uuid.uuid4())},
        )

    assert response.status_code == 401
    body = response.json()
    assert body["type"] == "unauthorized"
    assert body["status"] == 401
    assert body["title"] == "Sign-in required"
    assert body["detail"] == "Missing bearer token"
    assert response.headers["content-type"] == "application/problem+json"


async def test_list_tenants_returns_memberships_with_current_flag(
    session_seed: dict[str, UUID],
) -> None:
    app = _authed_app(_ctx_for(session_seed))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/api/v1/session/tenants")

        assert response.status_code == 200
        body = response.json()
        assert {row["id"] for row in body} == {
            str(session_seed["tenant_a"]),
            str(session_seed["tenant_b"]),
        }
        for row in body:
            assert set(row) == {"id", "name", "slug", "current", "default_company_id"}
            assert row["name"].startswith("Session5 ")
            assert row["current"] == (row["id"] == str(session_seed["tenant_a"]))
            assert row["default_company_id"] is None
async def test_list_tenants_reports_default_company(
    session_seed: dict[str, UUID],
) -> None:
    """The caller's default company rides on the membership (issue #109)."""
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        tenant_id = session_seed["tenant_a"]
        company_id = uuid.uuid4()
        await admin.execute(
            "INSERT INTO core.company (id, tenant_id, name, company_name)"
            " VALUES ($1, $2, $3, $4)",
            company_id,
            tenant_id,
            f"sess5co-{company_id.hex[:8]}",
            "Session5 Co",
        )
        await admin.execute(
            "INSERT INTO core.tenant_member (tenant_id, user_id, default_company_id)"
            " VALUES ($1, $2, $3)"
            " ON CONFLICT (tenant_id, user_id) DO UPDATE"
            " SET default_company_id = excluded.default_company_id",
            tenant_id,
            session_seed["user_id"],
            company_id,
        )
        try:
            app = _authed_app(_ctx_for(session_seed))
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://test"
            ) as client:
                response = await client.get("/api/v1/session/tenants")

            assert response.status_code == 200
            by_id = {row["id"]: row for row in response.json()}
            assert by_id[str(tenant_id)]["default_company_id"] == str(company_id)
            assert by_id[str(session_seed["tenant_b"])]["default_company_id"] is None

            # A soft-deleted company reads back as no company.
            await admin.execute(
                "UPDATE core.company SET deleted_at = now() WHERE id = $1", company_id
            )
            async with httpx.AsyncClient(
                transport=transport, base_url="http://test"
            ) as client:
                reread = await client.get("/api/v1/session/tenants")
            assert reread.status_code == 200
            assert {
                row["id"]: row["default_company_id"] for row in reread.json()
            } == {str(tenant_id): None, str(session_seed["tenant_b"]): None}
        finally:
            await admin.execute("DELETE FROM core.company WHERE id = $1", company_id)
    finally:
        await admin.close()


async def test_list_tenants_without_token_is_401() -> None:
    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/api/v1/session/tenants")

    assert response.status_code == 401


async def test_transaction_dependency_scopes_and_rejects(
    session_seed: dict[str, UUID],
) -> None:
    """GET /_tx_probe: 200 with the tenant inside the transaction, else 401."""
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        app = _authed_app(_ctx_for(session_seed))

        @app.get("/_tx_probe")
        async def _probe(tx: TransactionContext) -> dict[str, str]:
            tenant = await tx.connection.fetchval("SELECT current_setting('app.tenant_id')")
            return {"tenant_id": str(tenant)}

        # Prove the CurrentContext annotation still resolves for the probe.
        @app.get("/_ctx_probe")
        async def _ctx_probe(ctx: CurrentContext) -> dict[str, str]:
            return {"tenant_id": ctx.tenant_id}

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            ok = await client.get("/_tx_probe")
            assert ok.status_code == 200
            assert ok.json() == {"tenant_id": str(session_seed["tenant_a"])}

            ctx_ok = await client.get("/_ctx_probe")
            assert ctx_ok.status_code == 200

            # Revoke the A membership: the same token now gets 401.
            await admin.execute(
                "DELETE FROM core.user_role WHERE tenant_id = $1 AND user_id = $2",
                session_seed["tenant_a"],
                session_seed["user_id"],
            )
            revoked = await client.get("/_tx_probe")
            assert revoked.status_code == 401
            assert revoked.headers["www-authenticate"] == "Bearer"
    finally:
        await admin.close()
