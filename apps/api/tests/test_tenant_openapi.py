"""Per-tenant OpenAPI tests (issue #33, ARCHITECTURE.md §12).

``GET /api/v1/openapi.json`` renders the caller's entities — including
tenant custom fields — with the write-spec schemas the endpoints validate
against. The global ``/openapi.json`` keeps serving the static FastAPI
document untouched.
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
from erp_core.testing import create_identity_user, delete_identity_user
from fastapi import FastAPI
from scratch import disable_modules, drop_widget, enable_modules, ensure_widget

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")

pytestmark = pytest.mark.db

COMPANY = "core.Company"
WIDGET = "t99.Widget"


async def _make_member(admin: asyncpg.Connection, tag: str, roles: list[str]) -> dict[str, Any]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    await create_identity_user(admin, user_id, f"openapi33-{tag}-{user_id.hex}@test.example")
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"OpenAPI33 {tag}",
        f"o33-{tag}-{tenant_id.hex[:12]}",
    )
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
    )
    for role in roles:
        await admin.execute(
            "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, $3)",
            uuid.uuid4(),
            tenant_id,
            role,
        )
        role_id = await admin.fetchval(
            "SELECT id FROM core.role WHERE tenant_id = $1 AND name = $2", tenant_id, role
        )
        await admin.execute(
            "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
            tenant_id,
            user_id,
            role_id,
        )
    return {"tenant_id": tenant_id, "user_id": user_id, "roles": roles}


async def _add_user(
    admin: asyncpg.Connection, tenant_id: UUID, tag: str, role: str
) -> dict[str, UUID]:
    user_id = uuid.uuid4()
    await create_identity_user(admin, user_id, f"openapi33-{tag}-{user_id.hex}@test.example")
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
    )
    role_id = await admin.fetchval(
        "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, $3) RETURNING id",
        uuid.uuid4(),
        tenant_id,
        role,
    )
    await admin.execute(
        "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
        tenant_id,
        user_id,
        role_id,
    )
    return {"tenant_id": tenant_id, "user_id": user_id}


@pytest_asyncio.fixture
async def tenants() -> AsyncIterator[dict[str, Any]]:
    admin = await asyncpg.connect(ADMIN_DSN)
    await ensure_widget(admin)
    tenant_a = await _make_member(admin, "a", ["Tenant Admin"])
    tenant_b = await _make_member(admin, "b", ["Tenant Admin"])
    shop = await _make_member(admin, "shop", ["Tenant Admin"])
    seller = await _add_user(admin, shop["tenant_id"], "seller", "Sales User")
    visitor = await _add_user(admin, shop["tenant_id"], "visitor", "Visitor")
    for tenant_id in (tenant_a["tenant_id"], tenant_b["tenant_id"], shop["tenant_id"]):
        await enable_modules(admin, tenant_id)
    try:
        yield {"a": tenant_a, "b": tenant_b, "shop": shop, "seller": seller, "visitor": visitor}
    finally:
        try:
            for tenant_id in (tenant_a["tenant_id"], tenant_b["tenant_id"], shop["tenant_id"]):
                for table in (
                    "core.company",
                    "t99.widget",
                    "core.naming_counter",
                    "events.outbox",
                    "core.user_role",
                    "core.role",
                    "audit.change_log",
                ):
                    await admin.execute(f"DELETE FROM {table} WHERE tenant_id = $1", tenant_id)
            await admin.execute(
                "DELETE FROM meta.customization WHERE target IN ($1, $2)",
                COMPANY,
                WIDGET,
            )
            for uid in (
                tenant_a["user_id"],
                tenant_b["user_id"],
                shop["user_id"],
                seller["user_id"],
                visitor["user_id"],
            ):
                await admin.execute('DELETE FROM core."user" WHERE id = $1', uid)
            for tenant_id in (tenant_a["tenant_id"], tenant_b["tenant_id"], shop["tenant_id"]):
                await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
            for uid in (
                tenant_a["user_id"],
                tenant_b["user_id"],
                shop["user_id"],
                seller["user_id"],
                visitor["user_id"],
            ):
                await delete_identity_user(admin, uid)
            for tenant_id in (tenant_a["tenant_id"], tenant_b["tenant_id"], shop["tenant_id"]):
                await disable_modules(admin, tenant_id)
        finally:
            await drop_widget(admin)
            invalidate_all_cached()
            await admin.close()


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
    yield
    await close_pool()


def _app_for(member: dict[str, UUID], roles: tuple[str, ...]) -> FastAPI:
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


async def _request(app: FastAPI, path: str, **kwargs: Any) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.get(path, **kwargs)


async def _company_fields(tenant: dict[str, Any]) -> list[dict[str, Any]]:
    response = await _request(_app_for(tenant, ("Tenant Admin",)), f"/api/v1/meta/{COMPANY}")
    assert response.status_code == 200, response.text
    fields: list[dict[str, Any]] = response.json()["fields"]
    return fields


async def test_custom_field_in_own_document_only(tenants: dict[str, Any]) -> None:
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await admin.execute(
            "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
            " VALUES ($1, $2, 'custom_field', $3::jsonb)",
            tenants["a"]["tenant_id"],
            COMPANY,
            json.dumps({"name": "nickname", "type": "data", "label": "Nickname"}),
        )
        invalidate_all_cached()

        doc_a = await _request(_app_for(tenants["a"], ("Tenant Admin",)), "/api/v1/openapi.json")
        doc_b = await _request(_app_for(tenants["b"], ("Tenant Admin",)), "/api/v1/openapi.json")
        assert doc_a.status_code == 200, doc_a.text
        assert doc_b.status_code == 200, doc_b.text
        body_a = doc_a.json()
        body_b = doc_b.json()
        assert body_a["openapi"].startswith("3.1.")
        assert "nickname" in json.dumps(body_a)
        assert "nickname" not in json.dumps(body_b)
        # The write schema carries it exactly where validation enforces it.
        create_schema = body_a["components"]["schemas"]["CoreCompanyCreate"]
        assert "nickname" in json.dumps(create_schema)
        assert "nickname" not in json.dumps(body_b["components"]["schemas"])
        assert doc_a.headers["etag"] != doc_b.headers["etag"]

        # Optional fields take null, which empties them; required ones do not (#449).
        fields = {field["name"]: field for field in await _company_fields(tenants["a"])}
        for schema in ("CoreCompanyCreate", "CoreCompanyUpdate"):
            properties = body_a["components"]["schemas"][schema]["properties"]
            assert {"nickname", "company_name"} <= properties.keys() & fields.keys()
            for name in properties.keys() & fields.keys():
                takes_null = {"type": "null"} in properties[name].get("anyOf", [])
                assert takes_null is not fields[name].get("required", False), (schema, name)

        cached = await _request(
            _app_for(tenants["a"], ("Tenant Admin",)),
            "/api/v1/openapi.json",
            headers={"if-none-match": doc_a.headers["etag"]},
        )
        assert cached.status_code == 304
    finally:
        await admin.execute(
            "DELETE FROM meta.customization WHERE target = $1 AND tenant_id = $2",
            COMPANY,
            tenants["a"]["tenant_id"],
        )
        invalidate_all_cached()
        await admin.close()


async def test_document_honours_grants(tenants: dict[str, Any]) -> None:
    admin_doc = await _request(_app_for(tenants["shop"], ("Tenant Admin",)), "/api/v1/openapi.json")
    seller_doc = await _request(
        _app_for(tenants["seller"], ("Sales User",)), "/api/v1/openapi.json"
    )
    visitor_doc = await _request(_app_for(tenants["visitor"], ("Visitor",)), "/api/v1/openapi.json")
    assert admin_doc.status_code == 200
    assert seller_doc.status_code == 200
    assert visitor_doc.status_code == 200

    admin_paths = set(admin_doc.json()["paths"])
    seller_paths = set(seller_doc.json()["paths"])
    visitor_paths = set(visitor_doc.json()["paths"])

    assert f"/api/v1/resource/{COMPANY}" in admin_paths
    assert f"/api/v1/resource/{WIDGET}" in admin_paths
    # Sales User holds t99.Widget but no core.Company grant.
    assert f"/api/v1/resource/{WIDGET}" in seller_paths
    assert f"/api/v1/resource/{COMPANY}" not in seller_paths
    assert f"/api/v1/resource/{COMPANY}/bulk" not in seller_paths
    assert f"/api/v1/resource/{WIDGET}/bulk" in seller_paths
    # Comments ride on the read grant: visible wherever the document is.
    assert f"/api/v1/resource/{COMPANY}/{{document_id}}/comments" in admin_paths
    assert f"/api/v1/resource/{WIDGET}/{{document_id}}/comments" in seller_paths
    assert "/api/v1/resource/{document_id}/comments" not in visitor_paths
    assert f"/api/v1/resource/{WIDGET}/{{document_id}}/comments/{{comment_id}}" in seller_paths
    # Visitor holds nothing: no resource or meta entity paths leak.
    assert not any(path.startswith("/api/v1/resource/") for path in visitor_paths)
    assert not any(path.startswith("/api/v1/meta/core.") for path in visitor_paths)
    assert "/api/v1/meta/navigation" in visitor_doc.json()["paths"]


async def test_global_openapi_still_served(tenants: dict[str, Any]) -> None:
    response = await _request(_app_for(tenants["a"], ("Tenant Admin",)), "/openapi.json")
    assert response.status_code == 200
    assert response.json()["openapi"].startswith("3.1.")


async def test_tenant_openapi_route_is_rate_limit_exempt(tenants: dict[str, Any]) -> None:
    """The tenant document stays reachable under tiny limits (exempt path)."""
    import base64

    from erp_api.settings import ApiSettings

    def _part(payload: object) -> str:
        return base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")

    settings = ApiSettings()
    settings.rate_limit_enabled = True
    settings.rate_limit_max_requests = 1
    settings.rate_limit_window_seconds = 60.0
    settings.rate_limit_tenant_max_requests = 1
    settings.rate_limit_tenant_window_seconds = 60.0
    app = create_app(settings)

    member = tenants["a"]

    def _override() -> RequestContext:
        return RequestContext(
            user_id=str(member["user_id"]),
            tenant_id=str(member["tenant_id"]),
            roles=("Tenant Admin",),
            platform_admin=False,
            principal_type="user",
            scopes=(),
        )

    app.dependency_overrides[get_request_context] = _override
    token = (
        _part({"alg": "none"})
        + "."
        + _part({"tenant_id": str(member["tenant_id"]), "sub": str(member["user_id"])})
        + ".sig"
    )
    for _ in range(5):
        response = await _request(
            app,
            "/api/v1/openapi.json",
            headers={"authorization": f"Bearer {token}"},
        )
        assert response.status_code == 200, response.text
