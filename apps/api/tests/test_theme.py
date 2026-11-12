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

_VALID_OVERRIDE: dict[str, Any] = {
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
    assert "--primary: #1d4f91;" in body["css"]
    assert "--radius-md: 8px;" in body["css"]
    assert ':not([data-theme="light"])' in body["css"]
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
    # Idempotent: deleting when nothing is stored still answers 204.
    missing = await _request(app, "DELETE", "/api/v1/meta/theme")
    assert missing.status_code == 204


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


# ---------------------------------------------------------------------------
# Company themes (issue #109, §8, §17.7).
#
# One company per seed tenant; the fixture removes the companies and
# their ``theme/company/%`` rows afterwards so company tests never leak
# into each other or into the tenant-level suite above.
# ---------------------------------------------------------------------------

_COMPANY_LAYER: dict[str, Any] = {
    "extends": "justerp",
    "colors": {"sidebar": {"light": "#101010", "dark": "#0a0a0a"}},
    "radius": {"radius-md": "12px"},
}


async def _make_company(admin: asyncpg.Connection, tenant_id: UUID, tag: str) -> dict[str, UUID]:
    company_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO core.company (id, tenant_id, name, company_name) VALUES ($1, $2, $3, $4)",
        company_id,
        tenant_id,
        f"th109co-{tag}-{company_id.hex[:8]}",
        f"TH109 Co {tag}",
    )
    return {"tenant_id": tenant_id, "company_id": company_id}


@pytest_asyncio.fixture
async def companies(seed: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
    admin = await asyncpg.connect(ADMIN_DSN)
    company_a = await _make_company(admin, seed["tenant_a"]["tenant_id"], "a")
    company_b = await _make_company(admin, seed["tenant_b"]["tenant_id"], "b")
    try:
        yield {"company_a": company_a, "company_b": company_b}
    finally:
        try:
            for company in (company_a, company_b):
                await admin.execute(
                    "DELETE FROM meta.customization WHERE tenant_id = $1 AND target LIKE 'theme/%'",
                    company["tenant_id"],
                )
                await admin.execute("DELETE FROM core.company WHERE id = $1", company["company_id"])
        finally:
            await admin.close()


def _company_path(company: dict[str, UUID]) -> str:
    return f"/api/v1/meta/theme/companies/{company['company_id']}"


async def test_company_theme_defaults_to_tenant_theme(
    seed: dict[str, Any], companies: dict[str, Any]
) -> None:
    app = _app_for(seed["tenant_a"])
    response = await _request(app, "GET", _company_path(companies["company_a"]))
    assert response.status_code == 200
    body = response.json()
    assert body["id"] == "justerp"
    assert body["override"] is None
    assert body["company_layer"] is None
    assert body["company_id"] == str(companies["company_a"]["company_id"])
    assert ":root" in body["css"]
    assert response.headers["ETag"] == body["etag"]


async def test_company_theme_layers_over_tenant_theme(
    seed: dict[str, Any], companies: dict[str, Any]
) -> None:
    app = _app_for(seed["tenant_a"])
    tenant_put = await _request(app, "PUT", "/api/v1/meta/theme", json=_VALID_OVERRIDE)
    assert tenant_put.status_code == 200
    put = await _request(app, "PUT", _company_path(companies["company_a"]), json=_COMPANY_LAYER)
    assert put.status_code == 200
    body = put.json()
    # The tenant tokens survive under the company layer; the company wins.
    assert body["override"]["colors"]["primary"] == _VALID_OVERRIDE["colors"]["primary"]
    assert body["override"]["colors"]["sidebar"] == _COMPANY_LAYER["colors"]["sidebar"]
    assert body["override"]["radius"] == {"radius-md": "12px"}
    # Identity falls back to the tenant brand: one <style> carries the theme.
    assert body["id"] == "acme"
    assert ':root[data-brand="acme"]' in body["css"]
    assert "--radius-md: 12px;" in body["css"]
    assert body["company_layer"] == _COMPANY_LAYER

    get = await _request(app, "GET", _company_path(companies["company_a"]))
    assert get.status_code == 200
    assert get.json()["override"] == body["override"]

    # The tenant theme itself is untouched.
    tenant_get = await _request(app, "GET", "/api/v1/meta/theme")
    assert tenant_get.json()["override"] == _VALID_OVERRIDE
    assert tenant_get.headers["ETag"] != body["etag"]


async def test_company_theme_merges_per_mode(
    seed: dict[str, Any], companies: dict[str, Any]
) -> None:
    app = _app_for(seed["tenant_a"])
    tenant_put = await _request(app, "PUT", "/api/v1/meta/theme", json=_VALID_OVERRIDE)
    assert tenant_put.status_code == 200
    put = await _request(
        app,
        "PUT",
        _company_path(companies["company_a"]),
        json={"colors": {"primary": {"dark": "#9cc3f5"}}},
    )
    assert put.status_code == 200
    primary = put.json()["override"]["colors"]["primary"]
    assert primary == {"light": "#1d4f91", "dark": "#9cc3f5"}


async def test_company_theme_contrast_runs_on_merged_theme(
    seed: dict[str, Any], companies: dict[str, Any]
) -> None:
    app = _app_for(seed["tenant_a"])
    tenant_put = await _request(app, "PUT", "/api/v1/meta/theme", json=_VALID_OVERRIDE)
    assert tenant_put.status_code == 200
    # Each layer passes alone; the card the company adds kills primary links.
    response = await _request(
        app,
        "PUT",
        _company_path(companies["company_a"]),
        json={"colors": {"card": "#1d4f91"}},
    )
    assert response.status_code == 400
    fields = [error["field"] for error in response.json()["errors"]]
    assert "light.primary-on-card" in fields


async def test_company_theme_empty_layer_clears_to_tenant(
    seed: dict[str, Any], companies: dict[str, Any]
) -> None:
    app = _app_for(seed["tenant_a"])
    put = await _request(app, "PUT", _company_path(companies["company_a"]), json=_COMPANY_LAYER)
    assert put.status_code == 200
    cleared = await _request(app, "PUT", _company_path(companies["company_a"]), json={})
    assert cleared.status_code == 200
    assert cleared.json()["company_layer"] is None
    assert cleared.json()["override"] is None
    missing = await _request(app, "DELETE", _company_path(companies["company_a"]))
    assert missing.status_code == 404


async def test_company_theme_delete_resets_to_tenant(
    seed: dict[str, Any], companies: dict[str, Any]
) -> None:
    app = _app_for(seed["tenant_a"])
    tenant_put = await _request(app, "PUT", "/api/v1/meta/theme", json=_VALID_OVERRIDE)
    assert tenant_put.status_code == 200
    put = await _request(app, "PUT", _company_path(companies["company_a"]), json=_COMPANY_LAYER)
    assert put.status_code == 200
    deleted = await _request(app, "DELETE", _company_path(companies["company_a"]))
    assert deleted.status_code == 204
    get = await _request(app, "GET", _company_path(companies["company_a"]))
    assert get.json()["override"] == _VALID_OVERRIDE
    assert get.json()["company_layer"] is None
    missing = await _request(app, "DELETE", _company_path(companies["company_a"]))
    assert missing.status_code == 404


async def test_tenant_save_revalidates_company_layers(
    seed: dict[str, Any], companies: dict[str, Any]
) -> None:
    # A company layer with an explicit foreground passes on its own; a
    # later tenant primary that kills the pair rejects the tenant save
    # instead of 400ing every later company read.
    app = _app_for(seed["tenant_a"])
    layer = {
        "extends": "justerp",
        "colors": {"primary-foreground": {"light": "#eeeeee", "dark": "#04201f"}},
    }
    put = await _request(app, "PUT", _company_path(companies["company_a"]), json=layer)
    assert put.status_code == 200
    broken = {
        "id": "acme",
        "name": "Acme",
        "extends": "justerp",
        "colors": {"primary": {"light": "#377a66", "dark": "#7fb0f0"}},
    }
    denied = await _request(app, "PUT", "/api/v1/meta/theme", json=broken)
    assert denied.status_code == 400
    fields = [error["field"] for error in denied.json()["errors"]]
    company_id = str(companies["company_a"]["company_id"])
    assert f"companies/{company_id}.light.primary-foreground-on-primary" in fields
    # The rejected save changed nothing: the company still resolves.
    get = await _request(app, "GET", _company_path(companies["company_a"]))
    assert get.status_code == 200
    assert get.json()["company_layer"] == layer


async def test_company_theme_304_on_etag_match(
    seed: dict[str, Any], companies: dict[str, Any]
) -> None:
    app = _app_for(seed["tenant_a"])
    put = await _request(app, "PUT", _company_path(companies["company_a"]), json=_COMPANY_LAYER)
    assert put.status_code == 200
    etag = put.headers["ETag"]
    again = await _request(
        app, "GET", _company_path(companies["company_a"]), headers={"If-None-Match": etag}
    )
    assert again.status_code == 304


async def test_company_theme_unknown_company_404s(
    seed: dict[str, Any], companies: dict[str, Any]
) -> None:
    app = _app_for(seed["tenant_a"])
    ghost = f"/api/v1/meta/theme/companies/{uuid.uuid4()}"
    get = await _request(app, "GET", ghost)
    assert get.status_code == 404
    put = await _request(app, "PUT", ghost, json=_COMPANY_LAYER)
    assert put.status_code == 404
    deleted = await _request(app, "DELETE", ghost)
    assert deleted.status_code == 404


async def test_company_theme_rejects_malformed_id(
    seed: dict[str, Any], companies: dict[str, Any]
) -> None:
    app = _app_for(seed["tenant_a"])
    response = await _request(app, "GET", "/api/v1/meta/theme/companies/not-a-uuid")
    assert response.status_code == 400


async def test_company_theme_requires_admin(
    seed: dict[str, Any], companies: dict[str, Any]
) -> None:
    app = _app_for(seed["tenant_a"], roles=("Viewer",))
    readable = await _request(app, "GET", _company_path(companies["company_a"]))
    assert readable.status_code == 200
    put = await _request(app, "PUT", _company_path(companies["company_a"]), json=_COMPANY_LAYER)
    assert put.status_code == 403
    deleted = await _request(app, "DELETE", _company_path(companies["company_a"]))
    assert deleted.status_code == 403


async def test_company_theme_is_tenant_scoped(
    seed: dict[str, Any], companies: dict[str, Any]
) -> None:
    app_a = _app_for(seed["tenant_a"])
    app_b = _app_for(seed["tenant_b"])
    put = await _request(app_a, "PUT", _company_path(companies["company_a"]), json=_COMPANY_LAYER)
    assert put.status_code == 200
    # Tenant B cannot see or touch tenant A's company: same 404 as unknown.
    path = _company_path(companies["company_a"])
    assert (await _request(app_b, "GET", path)).status_code == 404
    assert (await _request(app_b, "PUT", path, json=_COMPANY_LAYER)).status_code == 404
    assert (await _request(app_b, "DELETE", path)).status_code == 404
    # Tenant B's own company is unaffected.
    get_b = await _request(app_b, "GET", _company_path(companies["company_b"]))
    assert get_b.json()["override"] is None


async def test_company_theme_write_is_audited(
    seed: dict[str, Any], companies: dict[str, Any]
) -> None:
    app = _app_for(seed["tenant_a"])
    put = await _request(app, "PUT", _company_path(companies["company_a"]), json=_COMPANY_LAYER)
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
    assert row is not None, "expected an audit row for the company theme write"
