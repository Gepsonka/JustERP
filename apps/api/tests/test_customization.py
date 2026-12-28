"""Tests for the tenant custom-field API (issue #13, §§6.5, 8, 12).

``POST/GET/PATCH/DELETE /api/v1/meta/{entity}/custom-fields`` runs
against the shared local database with per-test tenants; everything
seeded is deleted afterwards. The suite covers the admin-only write
gate, name/type/options validation, tenant isolation, ETag movement,
the audit trail, deactivation that keeps stored values, and
server-side validation of ``custom`` values on the generic resource API.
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
from erp_core.deps import RequestContext, get_request_context
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.testing import create_identity_user, delete_identity_user
from fastapi import FastAPI
from scratch import (
    delete_widget_rows,
    disable_modules,
    drop_widget,
    enable_modules,
    ensure_widget,
)

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")

pytestmark = pytest.mark.db

ENTITY = "t99.Widget"


async def _make_member(admin: asyncpg.Connection, tag: str) -> dict[str, UUID]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    role_id = uuid.uuid4()
    email = f"cf13api-{tag}-{user_id.hex}@test.example"
    slug = f"cf13api-{tag}-{tenant_id.hex[:12]}"
    await create_identity_user(admin, user_id, email)
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"CF13 API {tag}",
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
            await admin.execute("DELETE FROM meta.customization WHERE target = $1", ENTITY)
            await admin.execute("DELETE FROM meta.entity WHERE key = $1", "test.ChildDoc")
            for tenant in (tenant_a, tenant_b):
                await delete_widget_rows(admin, tenant["tenant_id"])
                await admin.execute(
                    "DELETE FROM core.naming_counter WHERE tenant_id = $1",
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
                await delete_identity_user(admin, tenant["user_id"])
                await disable_modules(admin, tenant["tenant_id"])
        finally:
            await drop_widget(admin)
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
    del tenant_id  # every read names its tenant; the admin connection needs no setting
    return await asyncpg.connect(ADMIN_DSN)


def _loyalty_body() -> dict[str, Any]:
    return {
        "name": "loyalty_tier",
        "type": "select",
        "label": "Loyalty tier",
        "options": ["Bronze", "Silver", "Gold"],
        "in_list_view": True,
    }


async def _meta_etag(app: FastAPI) -> str | None:
    response = await _request(app, "GET", f"/api/v1/meta/{ENTITY}")
    assert response.status_code == 200, response.text
    etag = response.headers.get("etag")
    return str(etag) if etag is not None else None


async def test_create_list_round_trip_and_meta_merge(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    etag_before = await _meta_etag(app)

    created = await _request(
        app, "POST", f"/api/v1/meta/{ENTITY}/custom-fields", json=_loyalty_body()
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["name"] == "loyalty_tier"
    assert body["options"] == ["Bronze", "Silver", "Gold"]
    assert body["in_list_view"] is True
    # "show in list" implies the filter bar too, unless overridden.
    assert body["in_filter"] is True

    listed = await _request(app, "GET", f"/api/v1/meta/{ENTITY}/custom-fields")
    assert listed.status_code == 200
    assert [item["name"] for item in listed.json()] == ["loyalty_tier"]

    meta = await _request(app, "GET", f"/api/v1/meta/{ENTITY}")
    assert meta.status_code == 200, meta.text
    names = [field["name"] for field in meta.json()["fields"]]
    assert "loyalty_tier" in names
    custom = next(field for field in meta.json()["fields"] if field["name"] == "loyalty_tier")
    assert custom["storage"] == "custom"
    assert custom["module"] == "tenant"
    assert meta.headers.get("etag") != etag_before


async def test_writes_require_tenant_admin(seed: dict[str, Any]) -> None:
    reader = _app_for(seed["tenant_a"], roles=("Sales User",))
    cases: list[tuple[str, str, dict[str, Any]]] = [
        ("POST", f"/api/v1/meta/{ENTITY}/custom-fields", {"json": _loyalty_body()}),
        ("PATCH", f"/api/v1/meta/{ENTITY}/custom-fields/loyalty_tier", {"json": {}}),
        ("DELETE", f"/api/v1/meta/{ENTITY}/custom-fields/loyalty_tier", {}),
    ]
    for method, path, kwargs in cases:
        response = await _request(reader, method, path, **kwargs)
        assert response.status_code == 403, (method, response.text)

    # Reading the field list is allowed with the entity read grant.
    admin = _app_for(seed["tenant_a"])
    assert (await _request(admin, "GET", f"/api/v1/meta/{ENTITY}/custom-fields")).status_code == 200
    nobody = _app_for(seed["tenant_a"], roles=("Nobody",))
    denied = await _request(nobody, "GET", f"/api/v1/meta/{ENTITY}/custom-fields")
    assert denied.status_code == 403, denied.text


@pytest.mark.parametrize(
    "name",
    ["Bad", "1abc", "a", "name", "custom", "widget_name", "has space", "has-dash"],
)
async def test_invalid_and_clashing_names_rejected(seed: dict[str, Any], name: str) -> None:
    app = _app_for(seed["tenant_a"])
    body = {**_loyalty_body(), "name": name}
    response = await _request(app, "POST", f"/api/v1/meta/{ENTITY}/custom-fields", json=body)
    assert response.status_code == 400, (name, response.text)
    assert any(error["field"] == "name" for error in response.json()["errors"])


async def test_duplicate_name_rejected(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    first = await _request(
        app, "POST", f"/api/v1/meta/{ENTITY}/custom-fields", json=_loyalty_body()
    )
    assert first.status_code == 201, first.text
    second = await _request(
        app, "POST", f"/api/v1/meta/{ENTITY}/custom-fields", json=_loyalty_body()
    )
    assert second.status_code == 400, second.text
    assert any(error["field"] == "name" for error in second.json()["errors"])


@pytest.mark.parametrize(
    "patch",
    [
        {"type": "link"},
        {"type": "select"},
        {"type": "select", "options": []},
        {"type": "select", "options": ["Gold", "Gold"]},
        {"type": "select", "options": ["  "]},
        {"type": "data", "options": ["Nope"]},
        {"label": ""},
        {"label": "x" * 121},
    ],
)
async def test_invalid_types_labels_options_rejected(
    seed: dict[str, Any], patch: dict[str, Any]
) -> None:
    app = _app_for(seed["tenant_a"])
    body = {**_loyalty_body()}
    body.pop("options", None)
    body.update(patch)
    response = await _request(app, "POST", f"/api/v1/meta/{ENTITY}/custom-fields", json=body)
    assert response.status_code == 400, (patch, response.text)
    assert response.json()["errors"], response.text


async def test_unknown_entity_is_404(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    response = await _request(
        app, "POST", "/api/v1/meta/nope.Nope/custom-fields", json=_loyalty_body()
    )
    assert response.status_code == 404, response.text


async def test_child_entity_takes_custom_fields_only(seed: dict[str, Any]) -> None:
    admin = await _admin()
    try:
        await admin.execute(
            "INSERT INTO meta.entity (key, module, table_name, label,"
            " is_child, definition) VALUES ($1, $2, $3, $4, true, '{}')",
            "test.ChildDoc",
            "test",
            "test.child_doc",
            "Child doc",
        )
        invalidate_all_cached()
        app = _app_for(seed["tenant_a"])
        # A row type takes custom fields (test_custom_row_fields.py, #554), but it
        # has no views and no fields of its own to override.
        for path, body in (
            ("view-patches", {"view": "form", "operations": []}),
            ("property-overrides", {"field": "name", "property": "label", "value": "x"}),
        ):
            url = f"/api/v1/meta/test.ChildDoc/{path}"
            response = await _request(app, "POST", url, json=body)
            assert response.status_code == 400, response.text
            assert [error["field"] for error in response.json()["errors"]] == ["entity"]
    finally:
        await admin.execute("DELETE FROM meta.entity WHERE key = $1", "test.ChildDoc")
        invalidate_all_cached()
        await admin.close()


async def test_patch_updates_and_type_is_immutable(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    created = await _request(
        app, "POST", f"/api/v1/meta/{ENTITY}/custom-fields", json=_loyalty_body()
    )
    assert created.status_code == 201, created.text

    patched = await _request(
        app,
        "PATCH",
        f"/api/v1/meta/{ENTITY}/custom-fields/loyalty_tier",
        json={
            "label": "Tier",
            "options": ["Bronze", "Silver", "Gold", "Platinum"],
            "required": True,
            "help_text": "Pick the member tier.",
        },
    )
    assert patched.status_code == 200, patched.text
    body = patched.json()
    assert body["label"] == "Tier"
    assert body["options"] == ["Bronze", "Silver", "Gold", "Platinum"]
    assert body["required"] is True
    assert body["help_text"] == "Pick the member tier."
    assert body["type"] == "select"

    meta = await _request(app, "GET", f"/api/v1/meta/{ENTITY}")
    custom = next(f for f in meta.json()["fields"] if f["name"] == "loyalty_tier")
    assert custom["required"] is True
    # The help text reaches the form where a module field's does (#544).
    assert custom["options"] == {
        "choices": ["Bronze", "Silver", "Gold", "Platinum"],
        "help": "Pick the member tier.",
    }

    frozen = await _request(
        app,
        "PATCH",
        f"/api/v1/meta/{ENTITY}/custom-fields/loyalty_tier",
        json={"type": "data"},
    )
    assert frozen.status_code in (400, 422), frozen.text

    missing = await _request(
        app, "PATCH", f"/api/v1/meta/{ENTITY}/custom-fields/nope", json={"label": "Nope"}
    )
    assert missing.status_code == 404, missing.text


async def test_delete_deactivates_but_keeps_values(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    created = await _request(
        app, "POST", f"/api/v1/meta/{ENTITY}/custom-fields", json=_loyalty_body()
    )
    assert created.status_code == 201, created.text

    document = (
        await _request(
            app,
            "POST",
            f"/api/v1/resource/{ENTITY}",
            json={"widget_name": "Keeps", "loyalty_tier": "Gold"},
        )
    ).json()

    deleted = await _request(app, "DELETE", f"/api/v1/meta/{ENTITY}/custom-fields/loyalty_tier")
    assert deleted.status_code == 204, deleted.text
    assert (await _request(app, "GET", f"/api/v1/meta/{ENTITY}/custom-fields")).json() == []

    admin = await _admin(seed["tenant_a"]["tenant_id"])
    try:
        stored = await admin.fetchrow(
            "SELECT custom FROM t99.widget WHERE tenant_id = $1 AND id = $2",
            seed["tenant_a"]["tenant_id"],
            UUID(document["id"]),
        )
    finally:
        await admin.close()
    assert stored is not None
    raw_custom = stored["custom"]
    custom_values = json.loads(raw_custom) if isinstance(raw_custom, str) else raw_custom
    assert custom_values.get("loyalty_tier") == "Gold"

    # Re-creating the same name re-activates the field and its values.
    recreated = await _request(
        app, "POST", f"/api/v1/meta/{ENTITY}/custom-fields", json=_loyalty_body()
    )
    assert recreated.status_code == 201, recreated.text
    reread = await _request(app, "GET", f"/api/v1/resource/{ENTITY}/{document['id']}")
    assert reread.json()["loyalty_tier"] == "Gold"

    gone = await _request(app, "DELETE", f"/api/v1/meta/{ENTITY}/custom-fields/loyalty_tier")
    assert gone.status_code == 204, gone.text
    missing = await _request(app, "DELETE", f"/api/v1/meta/{ENTITY}/custom-fields/loyalty_tier")
    assert missing.status_code == 404, missing.text


async def test_tenant_isolation(seed: dict[str, Any]) -> None:
    app_a = _app_for(seed["tenant_a"])
    app_b = _app_for(seed["tenant_b"])
    created = await _request(
        app_a, "POST", f"/api/v1/meta/{ENTITY}/custom-fields", json=_loyalty_body()
    )
    assert created.status_code == 201, created.text

    assert (await _request(app_b, "GET", f"/api/v1/meta/{ENTITY}/custom-fields")).json() == []
    meta_b = await _request(app_b, "GET", f"/api/v1/meta/{ENTITY}")
    assert "loyalty_tier" not in [f["name"] for f in meta_b.json()["fields"]]

    # The same name is free in the other tenant.
    other = await _request(
        app_b, "POST", f"/api/v1/meta/{ENTITY}/custom-fields", json=_loyalty_body()
    )
    assert other.status_code == 201, other.text
    # ... and one tenant cannot touch the other's field.
    cross = await _request(
        app_b,
        "PATCH",
        f"/api/v1/meta/{ENTITY}/custom-fields/loyalty_tier",
        json={"label": "Cross"},
    )
    assert cross.status_code == 200, cross.text
    unchanged = await _request(app_a, "GET", f"/api/v1/meta/{ENTITY}/custom-fields")
    assert unchanged.json()[0]["label"] == "Loyalty tier"


async def test_custom_values_validated_server_side(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    required_body = {**_loyalty_body(), "name": "vip_code", "type": "data", "label": "VIP"}
    del required_body["options"]
    required_body["required"] = True
    created = await _request(
        app, "POST", f"/api/v1/meta/{ENTITY}/custom-fields", json=required_body
    )
    assert created.status_code == 201, created.text
    tier = await _request(app, "POST", f"/api/v1/meta/{ENTITY}/custom-fields", json=_loyalty_body())
    assert tier.status_code == 201, tier.text

    missing_required = await _request(
        app, "POST", f"/api/v1/resource/{ENTITY}", json={"widget_name": "No VIP"}
    )
    assert missing_required.status_code == 400, missing_required.text
    assert any(error["field"] == "vip_code" for error in missing_required.json()["errors"])

    bad_choice = await _request(
        app,
        "POST",
        f"/api/v1/resource/{ENTITY}",
        json={"widget_name": "Bad", "vip_code": "v1", "loyalty_tier": "Diamond"},
    )
    assert bad_choice.status_code == 400, bad_choice.text

    unknown_key = await _request(
        app,
        "POST",
        f"/api/v1/resource/{ENTITY}",
        json={"widget_name": "Unknown", "vip_code": "v1", "nope": "x"},
    )
    assert unknown_key.status_code == 400, unknown_key.text

    ok = await _request(
        app,
        "POST",
        f"/api/v1/resource/{ENTITY}",
        json={"widget_name": "Fine", "vip_code": "v1", "loyalty_tier": "Silver"},
    )
    assert ok.status_code == 201, ok.text
    assert ok.json()["loyalty_tier"] == "Silver"

    filtered = await _request(
        app,
        "GET",
        f"/api/v1/resource/{ENTITY}",
        params={"filters": json.dumps({"field": "loyalty_tier", "op": "=", "value": "Silver"})},
    )
    assert filtered.status_code == 200, filtered.text
    assert len(filtered.json()["items"]) == 1


async def test_int_type_coerced_and_validated(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    body = {
        "name": "visit_count",
        "type": "int",
        "label": "Visits",
        "in_list_view": True,
    }
    created = await _request(app, "POST", f"/api/v1/meta/{ENTITY}/custom-fields", json=body)
    assert created.status_code == 201, created.text

    bad = await _request(
        app,
        "POST",
        f"/api/v1/resource/{ENTITY}",
        json={"widget_name": "Bad int", "visit_count": "many"},
    )
    assert bad.status_code == 400, bad.text

    ok = await _request(
        app,
        "POST",
        f"/api/v1/resource/{ENTITY}",
        json={"widget_name": "Counted", "visit_count": 3},
    )
    assert ok.status_code == 201, ok.text
    assert ok.json()["visit_count"] == 3


async def test_customization_write_is_audited(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    created = await _request(
        app, "POST", f"/api/v1/meta/{ENTITY}/custom-fields", json=_loyalty_body()
    )
    assert created.status_code == 201, created.text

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
    assert row is not None, "expected an audit row for the customization write"
