"""Tests for the compiled metadata endpoints (issue #9, ARCH §12).

``GET /api/v1/meta/{entity}`` and ``GET .../views/{view_type}`` run against
the shared local database with per-test tenants; everything seeded is
deleted afterwards. The only global rows touched are reads of the
pre-installed ``core.Company`` metadata plus tenant-scoped customizations
that are cleaned up.
"""

from __future__ import annotations

import json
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
from erp_core.db import close_pool
from erp_core.deps import RequestContext, get_request_context
from erp_core.metadata.compiler import invalidate_all_cached
from fastapi import FastAPI

ADMIN_DSN = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
)

pytestmark = pytest.mark.db


async def _make_member(admin: asyncpg.Connection, tag: str) -> dict[str, UUID]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    role_id = uuid.uuid4()
    email = f"meta9api-{tag}-{user_id.hex}@test.example"
    slug = f"m9api-{tag}-{tenant_id.hex[:12]}"
    await admin.execute(
        "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
        user_id,
        email,
    )
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Meta9 API {tag}",
        slug,
    )
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
    )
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
    return {"tenant_id": tenant_id, "user_id": user_id}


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
async def seed() -> AsyncIterator[dict[str, Any]]:
    admin = await asyncpg.connect(ADMIN_DSN)
    tenant_a = await _make_member(admin, "a")
    tenant_b = await _make_member(admin, "b")
    try:
        yield {"tenant_a": tenant_a, "tenant_b": tenant_b}
    finally:
        try:
            await admin.execute("DELETE FROM meta.customization WHERE target = $1", "core.Company")
            for tenant in (tenant_a, tenant_b):
                await admin.execute(
                    "DELETE FROM events.outbox WHERE tenant_id = $1", tenant["tenant_id"]
                )
                await admin.execute(
                    "DELETE FROM core.user_role WHERE tenant_id = $1", tenant["tenant_id"]
                )
                await admin.execute(
                    "DELETE FROM core.role WHERE tenant_id = $1", tenant["tenant_id"]
                )
                await admin.execute('DELETE FROM core."user" WHERE id = $1', tenant["user_id"])
                await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant["tenant_id"])
                # Last: the audit triggers on role/user_role fire during
                # teardown, so their rows are cleaned up here too.
                await admin.execute(
                    "DELETE FROM audit.change_log WHERE tenant_id = $1", tenant["tenant_id"]
                )
            for tenant in (tenant_a, tenant_b):
                await admin.execute("DELETE FROM auth.users WHERE id = $1", tenant["user_id"])
        finally:
            invalidate_all_cached()
            await admin.close()


def _ctx_for(member: dict[str, UUID]) -> RequestContext:
    return RequestContext(
        user_id=str(member["user_id"]),
        tenant_id=str(member["tenant_id"]),
        roles=("Tenant Admin",),
        platform_admin=False,
        principal_type="user",
        scopes=(),
    )


def _app_for(member: dict[str, UUID]) -> FastAPI:
    app = create_app()

    def _override() -> RequestContext:
        return _ctx_for(member)

    app.dependency_overrides[get_request_context] = _override
    return app


async def _get(app: FastAPI, path: str, headers: dict[str, str] | None = None) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.get(path, headers=headers or {})


async def test_meta_without_token_is_401() -> None:
    response = await _get(create_app(), "/api/v1/meta/core.Company")

    assert response.status_code == 401


async def test_meta_returns_compiled_company(seed: dict[str, Any]) -> None:
    response = await _get(_app_for(seed["tenant_a"]), "/api/v1/meta/core.Company")

    assert response.status_code == 200
    etag = response.headers["etag"]
    assert etag.startswith('"')
    body = response.json()
    assert body["key"] == "core.Company"
    assert body["module"] == "core"
    assert isinstance(body["metadata_version"], int)
    assert {field["name"] for field in body["fields"]} >= {"company_name", "country"}
    assert set(body["views"]) == {"form", "list"}


async def test_meta_etag_round_trip_is_304(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    first = await _get(app, "/api/v1/meta/core.Company")
    assert first.status_code == 200

    second = await _get(app, "/api/v1/meta/core.Company", {"if-none-match": first.headers["etag"]})

    assert second.status_code == 304
    assert second.content == b""
    assert second.headers["etag"] == first.headers["etag"]


async def test_meta_unknown_entity_is_404(seed: dict[str, Any]) -> None:
    response = await _get(_app_for(seed["tenant_a"]), "/api/v1/meta/nope.Nope")

    assert response.status_code == 404
    assert response.json()["type"] == "not_found"


async def test_meta_view_returns_layout_and_304(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    response = await _get(app, "/api/v1/meta/core.Company/views/form")

    assert response.status_code == 200
    assert response.json()["view_type"] == "form"
    assert response.json()["layout"]

    cached = await _get(
        app, "/api/v1/meta/core.Company/views/form", {"if-none-match": response.headers["etag"]}
    )
    assert cached.status_code == 304


async def test_meta_unknown_view_is_404(seed: dict[str, Any]) -> None:
    response = await _get(_app_for(seed["tenant_a"]), "/api/v1/meta/core.Company/views/bogus")

    assert response.status_code == 404


async def test_meta_custom_field_is_tenant_isolated(seed: dict[str, Any]) -> None:
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await admin.execute(
            "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
            " VALUES ($1, $2, 'custom_field', $3::jsonb)",
            seed["tenant_a"]["tenant_id"],
            "core.Company",
            json.dumps({"name": "nickname", "type": "data", "label": "Nickname"}),
        )
        tenant_a = await _get(_app_for(seed["tenant_a"]), "/api/v1/meta/core.Company")
        tenant_b = await _get(_app_for(seed["tenant_b"]), "/api/v1/meta/core.Company")
    finally:
        await admin.execute("DELETE FROM meta.customization WHERE target = $1", "core.Company")
        invalidate_all_cached()
        await admin.close()

    assert tenant_a.status_code == 200
    assert tenant_b.status_code == 200
    assert "nickname" in {field["name"] for field in tenant_a.json()["fields"]}
    assert "nickname" not in {field["name"] for field in tenant_b.json()["fields"]}
    assert tenant_a.headers["etag"] != tenant_b.headers["etag"]
    custom = next(field for field in tenant_a.json()["fields"] if field["name"] == "nickname")
    assert custom["storage"] == "custom"
