"""Tests for the tenant theme API (issue #109, §§8, 17.6, 17.7).

``GET/PUT/DELETE /api/v1/meta/theme`` and ``GET/PUT /meta/theme/mode``
run against the branch database with per-test tenants; everything seeded
is deleted afterwards. The suite covers the admin-only write gate,
readable-by-any-member GET, tenant isolation, ETag + 304, validation that
lists every issue at once (grammar and contrast), the adversarial
injection strings, audit rows, DELETE reset semantics, and the
caller-only theme mode preference.
"""

from __future__ import annotations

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
from erp_core.deps import RequestContext, get_request_context
from erp_core.metadata.compiler import invalidate_all_cached
from fastapi import FastAPI

ADMIN_DSN = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
)

pytestmark = pytest.mark.db

TARGET = "theme"

_VALID_OVERRIDE = {
    "id": "acme",
    "name": "Acme",
    "extends": "justerp",
    "colors": {"primary": {"light": "#1d4f91", "dark": "#7fb0f0"}},
    "radius": {"radius-md": "8px"},
}


async def _make_member(admin: asyncpg.Connection, tag: str) -> dict[str, UUID]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    role_id = uuid.uuid4()
    email = f"th109api-{tag}-{user_id.hex}@test.example"
    slug = f"th109api-{tag}-{tenant_id.hex[:12]}"
    await admin.execute(
        "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
        user_id,
        email,
    )
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"TH109 API {tag}",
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
    tenant_a = await _make_member(admin, "a")
    tenant_b = await _make_member(admin, "b")
    try:
        yield {"tenant_a": tenant_a, "tenant_b": tenant_b}
    finally:
        try:
            await admin.execute("DELETE FROM meta.customization WHERE target = $1", TARGET)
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
        finally:
            invalidate_all_cached()
            await admin.close()


def _ctx_for(member: dict[str, UUID], roles: tuple[str, ...] = ("Tenant Admin",)) -> RequestContext:
    return RequestContext(
        user_id=str(member["user_id"]),
        tenant_id=str(member["tenant_id"]),
        roles=roles,
        platform_admin=False,
        principal_type="user",
        scopes=(),
    )


def _app_for(member: dict[str, UUID], roles: tuple[str, ...] = ("Tenant Admin",)) -> FastAPI:
    app = create_app()

    def _override() -> RequestContext:
        return _ctx_for(member, roles)

    app.dependency_overrides[get_request_context] = _override
    return app


async def _request(app: FastAPI, method: str, path: str, **kwargs: Any) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.request(method, path, **kwargs)


async def _admin(tenant_id: UUID | None = None) -> asyncpg.Connection:
    conn = await asyncpg.connect(ADMIN_DSN)
    if tenant_id is not None:
        await conn.execute("SELECT set_config('app.tenant_id', $1, false)", str(tenant_id))
    return conn


async def test_get_default_theme_without_row(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    response = await _request(app, "GET", "/api/v1/meta/theme")
    assert response.status_code == 200
    body = response.json()
    assert body["id"] == "justerp"
    assert body["override"] is None
    assert ":root" in body["css"]
    assert response.headers["ETag"] == body["etag"]


async def test_get_theme_304_on_etag_match(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    first = await _request(app, "GET", "/api/v1/meta/theme")
    etag = first.headers["ETag"]
    second = await _request(app, "GET", "/api/v1/meta/theme", headers={"If-None-Match": etag})
    assert second.status_code == 304


async def test_get_theme_readable_by_non_admin(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"], roles=("Viewer",))
    response = await _request(app, "GET", "/api/v1/meta/theme")
    assert response.status_code == 200


async def test_put_then_get_round_trip(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    put = await _request(app, "PUT", "/api/v1/meta/theme", json=_VALID_OVERRIDE)
    assert put.status_code == 200
    body = put.json()
    assert body["id"] == "acme"
    assert body["override"]["radius"] == {"radius-md": "8px"}
    assert ':root[data-brand="acme"]' in body["css"]
    assert "--color-primary: #1d4f91;" in body["css"]
    assert put.headers["ETag"] == body["etag"]

    get = await _request(app, "GET", "/api/v1/meta/theme")
    assert get.status_code == 200
    assert get.json()["override"] == _VALID_OVERRIDE
    assert get.headers["ETag"] == body["etag"]


async def test_put_theme_is_audited(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    put = await _request(app, "PUT", "/api/v1/meta/theme", json=_VALID_OVERRIDE)
    assert put.status_code == 200
    admin = await _admin(seed["tenant_a"]["tenant_id"])
    try:
        row = await admin.fetchrow(
            "SELECT id FROM audit.change_log WHERE tenant_id = $1"
            " AND entity = $2 ORDER BY created_at DESC LIMIT 1",
            seed["tenant_a"]["tenant_id"],
            "meta.customization",
        )
    finally:
        await admin.close()
    assert row is not None, "expected an audit row for the theme write"


async def test_put_theme_requires_admin(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"], roles=("Viewer",))
    response = await _request(app, "PUT", "/api/v1/meta/theme", json=_VALID_OVERRIDE)
    assert response.status_code == 403


async def test_put_theme_lists_every_issue_at_once(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    response = await _request(
        app,
        "PUT",
        "/api/v1/meta/theme",
        json={
            "id": "t",
            "name": "T",
            "extends": "acme",
            "colors": {"nope": "#ffffff", "primary": "red"},
            "radius": {"radius-md": "6"},
        },
    )
    assert response.status_code == 400
    fields = {error["field"] for error in response.json()["errors"]}
    assert {
        "extends",
        "colors.nope",
        "colors.primary.light",
        "colors.primary.dark",
        "radius.radius-md",
    } <= fields


async def test_put_theme_rejects_contrast_failure(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    response = await _request(
        app,
        "PUT",
        "/api/v1/meta/theme",
        json={
            "id": "t",
            "name": "T",
            "extends": "justerp",
            "colors": {"primary": "#eeeeee", "primary-foreground": "#ffffff"},
        },
    )
    assert response.status_code == 400
    fields = [error["field"] for error in response.json()["errors"]]
    assert "light.primary-foreground-on-primary" in fields


@pytest.mark.parametrize(
    "evil",
    [
        "url(https://evil.example/x.css)",
        "expression(alert(1))",
        "#fff; color: red",
        "red } :root { --x: y",
        "{}",
        "/* comment */",
        "@import 'evil.css'",
        "a\\b",
        "var(--primary)",
        "rgb(255, 0, 0)",
        "#gggggg",
        "<script>alert(1)</script>",
        'x" onmouseover="alert(1)',
    ],
)
async def test_put_theme_rejects_injection_strings(seed: dict[str, Any], evil: str) -> None:
    app = _app_for(seed["tenant_a"])
    override = {
        "id": "t",
        "name": "T",
        "extends": "justerp",
        "colors": {"primary": evil},
        "radius": {"radius-md": evil},
        "shadow": {"shadow-sm": evil},
        "fonts": {"sans": evil},
    }
    response = await _request(app, "PUT", "/api/v1/meta/theme", json=override)
    assert response.status_code == 400
    assert response.json()["errors"]


async def test_tenants_never_receive_each_others_theme(seed: dict[str, Any]) -> None:
    app_a = _app_for(seed["tenant_a"])
    app_b = _app_for(seed["tenant_b"])
    put = await _request(app_a, "PUT", "/api/v1/meta/theme", json=_VALID_OVERRIDE)
    assert put.status_code == 200

    get_b = await _request(app_b, "GET", "/api/v1/meta/theme")
    assert get_b.status_code == 200
    assert get_b.json()["override"] is None
    assert get_b.json()["id"] == "justerp"

    # B's own write only affects B.
    put_b = await _request(app_b, "PUT", "/api/v1/meta/theme", json=_VALID_OVERRIDE)
    assert put_b.status_code == 200
    get_a = await _request(app_a, "GET", "/api/v1/meta/theme")
    assert get_a.json()["override"] == _VALID_OVERRIDE


async def test_delete_theme_resets_to_default(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    put = await _request(app, "PUT", "/api/v1/meta/theme", json=_VALID_OVERRIDE)
    assert put.status_code == 200
    deleted = await _request(app, "DELETE", "/api/v1/meta/theme")
    assert deleted.status_code == 204
    get = await _request(app, "GET", "/api/v1/meta/theme")
    assert get.json()["override"] is None
    missing = await _request(app, "DELETE", "/api/v1/meta/theme")
    assert missing.status_code == 404


async def test_delete_theme_requires_admin(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"], roles=("Viewer",))
    response = await _request(app, "DELETE", "/api/v1/meta/theme")
    assert response.status_code == 403


async def test_theme_mode_defaults_to_system(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"], roles=("Viewer",))
    response = await _request(app, "GET", "/api/v1/meta/theme/mode")
    assert response.status_code == 200
    assert response.json() == {"mode": "system"}


async def test_theme_mode_round_trip(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"], roles=("Viewer",))
    put = await _request(app, "PUT", "/api/v1/meta/theme/mode", json={"mode": "dark"})
    assert put.status_code == 200
    assert put.json() == {"mode": "dark"}
    get = await _request(app, "GET", "/api/v1/meta/theme/mode")
    assert get.json() == {"mode": "dark"}


async def test_theme_mode_rejects_unknown(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"], roles=("Viewer",))
    response = await _request(app, "PUT", "/api/v1/meta/theme/mode", json={"mode": "neon"})
    assert response.status_code == 400


async def test_theme_mode_is_caller_only(seed: dict[str, Any]) -> None:
    app_a = _app_for(seed["tenant_a"], roles=("Viewer",))
    app_b = _app_for(seed["tenant_b"], roles=("Viewer",))
    put = await _request(app_a, "PUT", "/api/v1/meta/theme/mode", json={"mode": "light"})
    assert put.status_code == 200
    get_b = await _request(app_b, "GET", "/api/v1/meta/theme/mode")
    assert get_b.json() == {"mode": "system"}
