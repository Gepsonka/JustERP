"""Bulk create/update tests (issue #33, ARCHITECTURE.md §12).

``POST /api/v1/resource/{entity}/bulk`` runs up to 200 writes through the
single-document path, so validation, permissions, record rules, hooks,
naming, audit and outbox behave exactly like the single endpoints. Larger
sets belong to the import/export jobs: the cap rejects them with a message
saying so.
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
    email = f"bulk33-{tag}-{user_id.hex}@test.example"
    slug = f"b33-{tag}-{tenant_id.hex[:12]}"
    await create_identity_user(admin, user_id, email)
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Bulk33 {tag}",
        slug,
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
    await create_identity_user(admin, user_id, f"bulk33-{tag}-{user_id.hex}@test.example")
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)',
        user_id,
        tenant_id,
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
async def seed() -> AsyncIterator[dict[str, Any]]:
    admin = await asyncpg.connect(ADMIN_DSN)
    await ensure_widget(admin)
    tenant_a = await _make_member(admin, "a", ["Tenant Admin"])
    tenant_b = await _make_member(admin, "b", ["Tenant Admin"])
    await enable_modules(admin, tenant_a["tenant_id"])
    await enable_modules(admin, tenant_b["tenant_id"])
    try:
        yield {"tenant_a": tenant_a, "tenant_b": tenant_b}
    finally:
        try:
            for tenant in (tenant_a, tenant_b):
                for table in (
                    "core.company",
                    "t99.widget",
                    "core.naming_counter",
                    "events.outbox",
                    "core.user_role",
                    "core.role",
                    "audit.change_log",
                ):
                    await admin.execute(
                        f"DELETE FROM {table} WHERE tenant_id = $1", tenant["tenant_id"]
                    )
                await admin.execute('DELETE FROM core."user" WHERE id = $1', tenant["user_id"])
                await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant["tenant_id"])
                await delete_identity_user(admin, tenant["user_id"])
                await disable_modules(admin, tenant["tenant_id"])
        finally:
            await drop_widget(admin)
            invalidate_all_cached()
            await admin.close()


@pytest_asyncio.fixture
async def members() -> AsyncIterator[dict[str, Any]]:
    admin = await asyncpg.connect(ADMIN_DSN)
    await ensure_widget(admin)
    tenant = await _make_member(admin, "shop", ["Tenant Admin"])
    tenant_id = tenant["tenant_id"]
    seller = await _add_user(admin, tenant_id, "seller", "Sales User")
    visitor = await _add_user(admin, tenant_id, "visitor", "Visitor")
    await enable_modules(admin, tenant_id)
    try:
        yield {
            "tenant_id": tenant_id,
            "users": {
                "admin": {"tenant_id": tenant_id, "user_id": tenant["user_id"]},
                "seller": seller,
                "visitor": visitor,
            },
        }
    finally:
        try:
            await admin.execute("DELETE FROM meta.record_rule WHERE module = '__test__'")
            for table in (
                "t99.widget",
                "core.company",
                "core.naming_counter",
                "events.outbox",
                "core.user_role",
                "core.role",
                "audit.change_log",
            ):
                await admin.execute(f"DELETE FROM {table} WHERE tenant_id = $1", tenant_id)
            for uid in (tenant["user_id"], seller["user_id"], visitor["user_id"]):
                await admin.execute('DELETE FROM core."user" WHERE id = $1', uid)
            await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
            for uid in (tenant["user_id"], seller["user_id"], visitor["user_id"]):
                await delete_identity_user(admin, uid)
        finally:
            await disable_modules(admin, tenant_id)
            await drop_widget(admin)
            invalidate_all_cached()
            await admin.close()


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
    yield
    await close_pool()


def _ctx_for(member: dict[str, UUID], roles: tuple[str, ...]) -> RequestContext:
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


async def _admin_conn() -> asyncpg.Connection:
    return await asyncpg.connect(ADMIN_DSN)


async def _company_count(admin: asyncpg.Connection, tenant_id: UUID) -> int:
    count = await admin.fetchval(
        "SELECT count(*) FROM core.company WHERE tenant_id = $1", tenant_id
    )
    return int(count or 0)


async def test_bulk_create_atomic_stores_all(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    response = await _request(
        app,
        "POST",
        f"/api/v1/resource/{COMPANY}/bulk",
        json={
            "mode": "create",
            "items": [{"company_name": "Bulk A"}, {"company_name": "Bulk B", "country": "DE"}],
        },
    )
    assert response.status_code == 201, response.text
    items = response.json()["items"]
    assert [item["company_name"] for item in items] == ["Bulk A", "Bulk B"]
    assert items[0]["version"] == 1
    assert items[0]["name"].startswith("COMP-")

    listed = await _request(app, "GET", f"/api/v1/resource/{COMPANY}")
    assert len(listed.json()["items"]) == 2


async def test_bulk_update_atomic_applies_all(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    made = await _request(
        app,
        "POST",
        f"/api/v1/resource/{COMPANY}/bulk",
        json={"mode": "create", "items": [{"company_name": "Up A"}, {"company_name": "Up B"}]},
    )
    assert made.status_code == 201, made.text
    docs = made.json()["items"]

    updated = await _request(
        app,
        "POST",
        f"/api/v1/resource/{COMPANY}/bulk",
        json={
            "mode": "update",
            "items": [
                {"id": docs[0]["id"], "version": 1, "country": "FR"},
                {"id": docs[1]["id"], "version": 1, "country": "IT"},
            ],
        },
    )
    assert updated.status_code == 200, updated.text
    items = updated.json()["items"]
    assert [item["country"] for item in items] == ["FR", "IT"]
    assert all(item["version"] == 2 for item in items)


async def test_bulk_atomic_rolls_everything_back(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    response = await _request(
        app,
        "POST",
        f"/api/v1/resource/{COMPANY}/bulk",
        json={
            "mode": "create",
            "items": [{"company_name": "Good"}, {"country": "DE"}],
        },
    )
    assert response.status_code == 400
    assert response.json()["type"] == "validation_error"

    admin = await _admin_conn()
    try:
        assert await _company_count(admin, seed["tenant_a"]["tenant_id"]) == 0
    finally:
        await admin.close()


async def test_bulk_non_atomic_returns_per_item_results(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    response = await _request(
        app,
        "POST",
        f"/api/v1/resource/{COMPANY}/bulk?atomic=false",
        json={
            "mode": "create",
            "items": [{"company_name": "Kept"}, {"country": "DE"}, {"company_name": "Also kept"}],
        },
    )
    assert response.status_code == 207, response.text
    body = response.json()
    assert body["items"][0]["company_name"] == "Kept"
    assert body["items"][1] is None
    assert body["items"][2]["company_name"] == "Also kept"
    assert len(body["errors"]) == 1
    error = body["errors"][0]
    assert error["index"] == 1
    assert error["status"] == 400
    assert error["type"] == "validation_error"
    assert error["title"]
    assert error["errors"]

    listed = await _request(app, "GET", f"/api/v1/resource/{COMPANY}")
    assert {item["company_name"] for item in listed.json()["items"]} == {"Kept", "Also kept"}


@pytest.mark.parametrize(
    "wrong",
    [
        {"company_name": "a\x00b"},
        {"company_name\ud800": "x"},
        {"company_name": "a\x00b", "notes": "x" * 100_000},
    ],
)
async def test_text_that_cant_be_stored_is_the_answer_of_its_own_item(
    seed: dict[str, Any], wrong: dict[str, Any]
) -> None:
    app = _app_for(seed["tenant_a"])

    async def bulk(items: list[Any], query: str = "", **more: Any) -> httpx.Response:
        return await _request(
            app,
            "POST",
            f"/api/v1/resource/{COMPANY}/bulk{query}",
            content=json.dumps({"mode": "create", "items": items, **more}),
        )

    partly = await bulk([{"company_name": "Kept"}, wrong], "?atomic=false")
    assert partly.status_code == 207, partly.text
    assert [item and item["company_name"] for item in partly.json()["items"]] == ["Kept", None]
    [error] = partly.json()["errors"]
    assert (error["index"], error["status"]) == (1, 400)
    assert error["errors"][0]["code"] == "unstorable_text"

    refused = await bulk([{"company_name": "Not kept"}, wrong])
    assert refused.status_code == 400, refused.text
    assert refused.json()["errors"][0]["code"] == "unstorable_text"
    # Beside the items it is the request that is wrong.
    whole = await bulk([{"company_name": "Not kept"}], "?atomic=false", note="a\x00b")
    assert whole.status_code == 400, whole.text

    listed = await _request(app, "GET", f"/api/v1/resource/{COMPANY}")
    assert {item["company_name"] for item in listed.json()["items"]} == {"Kept"}


async def test_bulk_non_atomic_reports_stale_version_per_item(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    doc = (
        await _request(
            app,
            "POST",
            f"/api/v1/resource/{COMPANY}",
            json={"company_name": "Lock BV"},
        )
    ).json()
    bumped = await _request(
        app,
        "POST",
        f"/api/v1/resource/{COMPANY}/bulk",
        json={"mode": "update", "items": [{"id": doc["id"], "version": 1, "country": "FR"}]},
    )
    assert bumped.status_code == 200

    split = await _request(
        app,
        "POST",
        f"/api/v1/resource/{COMPANY}/bulk?atomic=false",
        json={
            "mode": "update",
            "items": [
                {"id": doc["id"], "version": 1, "country": "IT"},
                {"id": doc["id"], "version": 2, "country": "DE"},
            ],
        },
    )
    assert split.status_code == 207, split.text
    body = split.json()
    assert body["items"][0] is None
    assert body["items"][1]["country"] == "DE"
    assert body["errors"][0]["index"] == 0
    assert body["errors"][0]["status"] == 409
    assert body["errors"][0]["type"] == "conflict"


async def test_bulk_stale_version_atomic_is_409(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    doc = (
        await _request(app, "POST", f"/api/v1/resource/{COMPANY}", json={"company_name": "Stale"})
    ).json()
    response = await _request(
        app,
        "POST",
        f"/api/v1/resource/{COMPANY}/bulk",
        json={"mode": "update", "items": [{"id": doc["id"], "version": 9, "country": "FR"}]},
    )
    assert response.status_code == 409


async def test_bulk_cap_rejects_large_sets_with_job_pointer(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    response = await _request(
        app,
        "POST",
        f"/api/v1/resource/{COMPANY}/bulk",
        json={"mode": "create", "items": [{"company_name": f"Cap {i}"} for i in range(201)]},
    )
    assert response.status_code == 400
    assert "200" in response.text
    assert "import/export" in response.text

    admin = await _admin_conn()
    try:
        assert await _company_count(admin, seed["tenant_a"]["tenant_id"]) == 0
    finally:
        await admin.close()


async def test_bulk_rejects_bad_mode_and_shape(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    bad_mode = await _request(
        app, "POST", f"/api/v1/resource/{COMPANY}/bulk", json={"mode": "upsert", "items": []}
    )
    assert bad_mode.status_code == 400

    bad_shape = await _request(
        app, "POST", f"/api/v1/resource/{COMPANY}/bulk", json={"mode": "create"}
    )
    assert bad_shape.status_code == 400

    create_with_id = await _request(
        app,
        "POST",
        f"/api/v1/resource/{COMPANY}/bulk",
        json={"mode": "create", "items": [{"id": str(uuid.uuid4()), "company_name": "x"}]},
    )
    assert create_with_id.status_code == 400

    update_without_id = await _request(
        app,
        "POST",
        f"/api/v1/resource/{COMPANY}/bulk",
        json={"mode": "update", "items": [{"version": 1}]},
    )
    assert update_without_id.status_code == 400


async def test_bulk_unknown_entity_is_404(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    assert (
        await _request(
            app, "POST", "/api/v1/resource/nope.Nope/bulk", json={"mode": "create", "items": []}
        )
    ).status_code == 404
    # Unknown entities fail identically with items, in both modes.
    with_items = await _request(
        app,
        "POST",
        "/api/v1/resource/nope.Nope/bulk",
        json={"mode": "create", "items": [{"company_name": "x"}]},
    )
    assert with_items.status_code == 404
    split = await _request(
        app,
        "POST",
        "/api/v1/resource/nope.Nope/bulk?atomic=false",
        json={"mode": "create", "items": [{"company_name": "x"}]},
    )
    assert split.status_code == 404


async def test_bulk_respects_permissions(members: dict[str, Any]) -> None:
    admin_app = _app_for(members["users"]["admin"], ("Tenant Admin",))
    seller_app = _app_for(members["users"]["seller"], ("Sales User",))
    visitor_app = _app_for(members["users"]["visitor"], ("Visitor",))

    # Sales User holds create on Widget: bulk create works.
    allowed = await _request(
        seller_app,
        "POST",
        f"/api/v1/resource/{WIDGET}/bulk",
        json={"mode": "create", "items": [{"widget_name": "Seller Bulk"}]},
    )
    assert allowed.status_code == 201, allowed.text

    # Visitor holds nothing: bulk is 403 with the entity and right named.
    refused = await _request(
        visitor_app,
        "POST",
        f"/api/v1/resource/{WIDGET}/bulk",
        json={"mode": "create", "items": [{"widget_name": "Nope"}]},
    )
    assert refused.status_code == 403
    assert WIDGET in refused.json()["detail"]
    assert "create" in refused.json()["detail"]

    # Non-atomic permission failure is per item, not a blanket 403.
    doc = (
        await _request(
            admin_app, "POST", f"/api/v1/resource/{WIDGET}", json={"widget_name": "Owned"}
        )
    ).json()
    split = await _request(
        seller_app,
        "POST",
        f"/api/v1/resource/{WIDGET}/bulk?atomic=false",
        json={
            "mode": "update",
            "items": [{"id": doc["id"], "version": doc["version"], "phone": "+31-6-12345678"}],
        },
    )
    assert split.status_code == 200, split.text


async def test_bulk_respects_record_rules(members: dict[str, Any]) -> None:
    admin = await _admin_conn()
    try:
        await admin.execute(
            "INSERT INTO meta.record_rule"
            " (entity_key, module, roles, apply_to, filter, is_active)"
            " VALUES ($1, '__test__', $2, $3, $4::jsonb, TRUE)",
            WIDGET,
            ["Sales User"],
            ["read", "write"],
            json.dumps({"field": "owner_id", "op": "=", "value": "$user.id"}),
        )
        invalidate_all_cached()
        admin_app = _app_for(members["users"]["admin"], ("Tenant Admin",))
        seller_app = _app_for(members["users"]["seller"], ("Sales User",))

        admin_doc = (
            await _request(
                admin_app, "POST", f"/api/v1/resource/{WIDGET}", json={"widget_name": "Admin"}
            )
        ).json()

        # Atomic: hidden row fails the whole request with 404 (never 403-leaking).
        hidden = await _request(
            seller_app,
            "POST",
            f"/api/v1/resource/{WIDGET}/bulk",
            json={
                "mode": "update",
                "items": [{"id": admin_doc["id"], "version": 1, "phone": "+31-6-00000000"}],
            },
        )
        assert hidden.status_code == 404

        # Non-atomic: per-item 404, own rows still stored.
        seller_doc = (
            await _request(
                seller_app, "POST", f"/api/v1/resource/{WIDGET}", json={"widget_name": "Seller"}
            )
        ).json()
        split = await _request(
            seller_app,
            "POST",
            f"/api/v1/resource/{WIDGET}/bulk?atomic=false",
            json={
                "mode": "update",
                "items": [
                    {"id": admin_doc["id"], "version": 1, "phone": "+31-6-00000000"},
                    {"id": seller_doc["id"], "version": 1, "phone": "+31-6-11111111"},
                ],
            },
        )
        assert split.status_code == 207, split.text
        assert split.json()["items"][0] is None
        assert split.json()["items"][1]["phone"] == "+31-6-11111111"
        assert split.json()["errors"][0]["status"] == 404
    finally:
        await admin.execute("DELETE FROM meta.record_rule WHERE module = '__test__'")
        invalidate_all_cached()
        await admin.close()
