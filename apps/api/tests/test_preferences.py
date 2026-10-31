"""Tests for the per-user view preferences API (issue #16, §8 layer 4).

``GET/PUT /api/v1/meta/{entity}/views/{view_type}/preferences`` runs
against the shared local database with per-test tenants; everything
seeded is deleted afterwards. The suite covers the caller-only gate (a
caller can never read or write another user's or another tenant's
settings), validation against the compiled entity (unknown fields,
unknown view types, bad filter DSL, size caps), defaults for unset rows,
and that preferences never move the metadata ETag.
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
from erp_core.db import engine_transaction_for
from erp_core.deps import RequestContext, get_request_context
from erp_core.metadata.compiler import get_compiled_entity, invalidate_all_cached
from fastapi import FastAPI
from scratch import disable_modules, drop_widget, enable_modules, ensure_widget

ADMIN_DSN = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
)

pytestmark = pytest.mark.db

ENTITY = "t99.Widget"
VIEW = "form"
PATH = f"/api/v1/meta/{ENTITY}/views/{VIEW}/preferences"


async def _make_member(admin: asyncpg.Connection, tag: str) -> dict[str, UUID]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    role_id = uuid.uuid4()
    email = f"pref16-{tag}-{user_id.hex}@test.example"
    slug = f"pref16-{tag}-{tenant_id.hex[:12]}"
    await admin.execute(
        "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
        user_id,
        email,
    )
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Pref16 {tag}",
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
    from erp_core.db import close_pool

    yield
    await close_pool()


@pytest_asyncio.fixture
async def seed() -> AsyncIterator[dict[str, Any]]:
    admin = await asyncpg.connect(ADMIN_DSN)
    await ensure_widget(admin)
    tenant_a = await _make_member(admin, "a")
    tenant_b = await _make_member(admin, "b")
    await enable_modules(admin, tenant_a["tenant_id"])
    await enable_modules(admin, tenant_b["tenant_id"])
    try:
        yield {"tenant_a": tenant_a, "tenant_b": tenant_b}
    finally:
        try:
            for tenant in (tenant_a, tenant_b):
                await admin.execute(
                    "DELETE FROM core.user_view_settings WHERE tenant_id = $1",
                    tenant["tenant_id"],
                )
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
                await admin.execute(
                    "DELETE FROM audit.change_log WHERE tenant_id = $1", tenant["tenant_id"]
                )
            for tenant in (tenant_a, tenant_b):
                await admin.execute("DELETE FROM auth.users WHERE id = $1", tenant["user_id"])
                await disable_modules(admin, tenant["tenant_id"])
        finally:
            await drop_widget(admin)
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


async def _request(app: FastAPI, method: str, path: str, **kwargs: Any) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.request(method, path, **kwargs)


async def _meta_etag(app: FastAPI) -> str | None:
    response = await _request(app, "GET", f"/api/v1/meta/{ENTITY}")
    assert response.status_code == 200, response.text
    etag = response.headers.get("etag")
    return str(etag) if etag is not None else None


def _body() -> dict[str, Any]:
    return {
        "columns": ["widget_name", "email"],
        "saved_filters": [
            {"name": "Mine", "filter": {"field": "widget_name", "op": "=", "value": "x"}}
        ],
        "default_sort": {"field": "widget_name", "direction": "asc"},
    }


async def test_read_defaults_when_unset(seed: dict[str, Any]) -> None:
    response = await _request(_app_for(seed["tenant_a"]), "GET", PATH)
    assert response.status_code == 200, response.text
    assert response.json() == {"columns": None, "saved_filters": [], "default_sort": None}


async def test_write_then_read_roundtrip(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    put = await _request(app, "PUT", PATH, json=_body())
    assert put.status_code == 200, put.text
    assert put.json()["columns"] == ["widget_name", "email"]
    assert put.json()["saved_filters"][0]["name"] == "Mine"
    assert put.json()["default_sort"] == {"field": "widget_name", "direction": "asc"}
    got = await _request(app, "GET", PATH)
    assert got.status_code == 200, got.text
    assert got.json() == put.json()


async def test_settings_are_caller_only(seed: dict[str, Any]) -> None:
    app_a = _app_for(seed["tenant_a"])
    put = await _request(app_a, "PUT", PATH, json=_body())
    assert put.status_code == 200, put.text
    # Another user in another tenant sees defaults, not tenant A's settings.
    app_b = _app_for(seed["tenant_b"])
    other = await _request(app_b, "GET", PATH)
    assert other.status_code == 200, other.text
    assert other.json() == {"columns": None, "saved_filters": [], "default_sort": None}
    # Per-user writes stay independent: B's settings never touch A's row.
    body_b = dict(_body(), columns=["phone"])
    put_b = await _request(app_b, "PUT", PATH, json=body_b)
    assert put_b.status_code == 200, put_b.text
    again_a = await _request(app_a, "GET", PATH)
    assert again_a.status_code == 200, again_a.text
    assert again_a.json()["columns"] == ["widget_name", "email"]


async def test_rejects_unknown_field_column_sort_and_view(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    bad_columns = dict(_body(), columns=["nope"])
    response = await _request(app, "PUT", PATH, json=bad_columns)
    assert response.status_code == 400, response.text
    assert "nope" in response.text
    bad_sort = dict(_body(), default_sort={"field": "nope", "direction": "asc"})
    response = await _request(app, "PUT", PATH, json=bad_sort)
    assert response.status_code == 400, response.text
    bad_view = await _request(
        app, "PUT", f"/api/v1/meta/{ENTITY}/views/board/preferences", json=_body()
    )
    assert bad_view.status_code == 404, bad_view.text
    bad_entity = await _request(
        app, "PUT", "/api/v1/meta/t99.NoSuch/views/form/preferences", json=_body()
    )
    assert bad_entity.status_code == 404, bad_entity.text


async def test_rejects_bad_filter_dsl(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    unknown_field = dict(
        _body(),
        saved_filters=[{"name": "Bad", "filter": {"field": "nope", "op": "=", "value": "x"}}],
    )
    response = await _request(app, "PUT", PATH, json=unknown_field)
    assert response.status_code == 400, response.text
    assert "nope" in response.text
    bad_op = dict(
        _body(),
        saved_filters=[
            {"name": "Bad", "filter": {"field": "widget_name", "op": "~~", "value": "x"}}
        ],
    )
    response = await _request(app, "PUT", PATH, json=bad_op)
    assert response.status_code == 400, response.text


async def test_rejects_oversized_payloads(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    too_many = dict(_body(), columns=["widget_name"] * 101)
    response = await _request(app, "PUT", PATH, json=too_many)
    assert response.status_code == 400, response.text
    too_many_filters = dict(
        _body(),
        saved_filters=[
            {"name": f"f{i}", "filter": {"field": "widget_name", "op": "=", "value": "x"}}
            for i in range(21)
        ],
    )
    response = await _request(app, "PUT", PATH, json=too_many_filters)
    assert response.status_code == 400, response.text


async def test_preferences_do_not_move_the_metadata_etag(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    before = await _meta_etag(app)
    put = await _request(app, "PUT", PATH, json=_body())
    assert put.status_code == 200, put.text
    after = await _meta_etag(app)
    assert before == after


async def test_compiled_entity_lists_filterable_fields(seed: dict[str, Any]) -> None:
    member = seed["tenant_a"]
    async with engine_transaction_for(
        user_id=str(member["user_id"]), tenant_id=str(member["tenant_id"])
    ) as tx:
        document, _etag = await get_compiled_entity(
            tx, tenant_id=member["tenant_id"], entity_key=ENTITY
        )
    assert {field.name for field in document.fields} >= {"widget_name", "email"}
    assert json.loads(json.dumps(document.model_dump(mode="json")))["key"] == ENTITY
