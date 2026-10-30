"""Tests for the generic resource API v0 (issue #10, ARCH §§11-12).

``GET/POST /api/v1/resource/{entity}`` and ``GET/PATCH .../{id}`` run
against the shared local database with per-test tenants; everything seeded
is deleted afterwards. The suite covers the create → read → update round
trip, tenant isolation, write validation, optimistic locking (409 with the
current version), keyset pagination with tied sort values, the filter DSL,
custom fields, same-transaction outbox/audit writes, and rollback when a
hook fails.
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
from erp_api.registries import EngineRegistries
from erp_core.controllers import Controller, ControllerRegistry
from erp_core.db import close_pool
from erp_core.deps import RequestContext, get_request_context
from erp_core.errors import ValidationError
from erp_core.hooks import HookRegistry
from erp_core.metadata.compiler import invalidate_all_cached
from fastapi import FastAPI

ADMIN_DSN = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
)

pytestmark = pytest.mark.db

ENTITY = "core.Company"


async def _make_member(admin: asyncpg.Connection, tag: str) -> dict[str, UUID]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    role_id = uuid.uuid4()
    email = f"res10api-{tag}-{user_id.hex}@test.example"
    slug = f"r10api-{tag}-{tenant_id.hex[:12]}"
    await admin.execute(
        "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
        user_id,
        email,
    )
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Res10 API {tag}",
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
    """Drop the process-wide engine pool after each test (fresh event loop)."""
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
            await admin.execute("DELETE FROM meta.customization WHERE target = $1", ENTITY)
            for tenant in (tenant_a, tenant_b):
                await admin.execute(
                    "DELETE FROM core.company WHERE tenant_id = $1", tenant["tenant_id"]
                )
                await admin.execute(
                    "DELETE FROM core.naming_counter WHERE tenant_id = $1", tenant["tenant_id"]
                )
                await admin.execute(
                    "DELETE FROM audit.change_log WHERE tenant_id = $1", tenant["tenant_id"]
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


def _app_for(member: dict[str, UUID], registries: EngineRegistries | None = None) -> FastAPI:
    app = create_app()

    def _override() -> RequestContext:
        return _ctx_for(member)

    app.dependency_overrides[get_request_context] = _override
    if registries is not None:
        app.state.engine_registries = registries
    return app


def _registries(
    *,
    hook: Any = None,
    event: str = "before_insert",
    controller: type[Controller] | None = None,
) -> EngineRegistries:
    hooks = HookRegistry()
    if hook is not None:
        hooks.register(ENTITY, event, hook)  # type: ignore[arg-type]
    hooks.freeze(module_order=["core"])
    controllers = ControllerRegistry()
    if controller is not None:
        controllers.register_owner(ENTITY, controller)
    controllers.freeze(module_order=["core"])
    return EngineRegistries(
        controllers=controllers, hooks=hooks, order=("core",), dependencies={"core": ()}
    )


async def _request(app: FastAPI, method: str, path: str, **kwargs: Any) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.request(method, path, **kwargs)


async def _create(app: FastAPI, body: dict[str, Any] | None = None) -> httpx.Response:
    return await _request(
        app, "POST", f"/api/v1/resource/{ENTITY}", json=body or {"company_name": "Acme"}
    )


async def _admin() -> asyncpg.Connection:
    return await asyncpg.connect(ADMIN_DSN)


async def test_create_read_update_round_trip(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])

    created = await _create(app, {"company_name": "Acme", "country": "DE"})
    assert created.status_code == 201, created.text
    document = created.json()
    assert document["company_name"] == "Acme"
    assert document["country"] == "DE"
    assert document["version"] == 1
    assert document["docstatus"] == 0
    assert document["name"].startswith("COMP-")
    document_id = document["id"]

    read = await _request(app, "GET", f"/api/v1/resource/{ENTITY}/{document_id}")
    assert read.status_code == 200
    assert read.json() == document

    patched = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/{ENTITY}/{document_id}",
        json={"version": 1, "country": "FR"},
    )
    assert patched.status_code == 200, patched.text
    updated = patched.json()
    assert updated["country"] == "FR"
    assert updated["version"] == 2
    assert updated["company_name"] == "Acme"

    reread = await _request(app, "GET", f"/api/v1/resource/{ENTITY}/{document_id}")
    assert reread.status_code == 200
    assert reread.json()["version"] == 2


async def test_write_without_token_is_401() -> None:
    assert (await _create(create_app())).status_code == 401


async def test_unknown_entity_is_404(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    assert (await _request(app, "GET", "/api/v1/resource/nope.Nope")).status_code == 404
    response = await _request(app, "POST", "/api/v1/resource/nope.Nope", json={"x": 1})
    assert response.status_code == 404
    assert response.json()["type"] == "not_found"


async def test_unknown_document_and_bad_id_are_404(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    missing = str(uuid.uuid4())
    assert (await _request(app, "GET", f"/api/v1/resource/{ENTITY}/{missing}")).status_code == 404
    assert (
        await _request(app, "PATCH", f"/api/v1/resource/{ENTITY}/{missing}", json={"version": 1})
    ).status_code == 404
    assert (await _request(app, "GET", f"/api/v1/resource/{ENTITY}/not-a-uuid")).status_code == 404


async def test_unknown_field_is_400(seed: dict[str, Any]) -> None:
    response = await _create(_app_for(seed["tenant_a"]), {"company_name": "Acme", "bogus": 1})

    assert response.status_code == 400
    body = response.json()
    assert body["type"] == "validation_error"
    assert any(error["field"] == "bogus" for error in body["errors"])


async def test_read_only_fields_are_400(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    for denied in ("docstatus", "version", "name", "id", "created_at"):
        response = await _create(app, {"company_name": "Acme", denied: 1})
        assert response.status_code == 400, denied
        assert any(error["field"] == denied for error in response.json()["errors"]), denied


async def test_missing_required_field_is_400(seed: dict[str, Any]) -> None:
    response = await _create(_app_for(seed["tenant_a"]), {"country": "DE"})

    assert response.status_code == 400
    assert any(error["field"] == "company_name" for error in response.json()["errors"])


async def test_non_json_body_is_400(seed: dict[str, Any]) -> None:
    response = await _request(
        _app_for(seed["tenant_a"]),
        "POST",
        f"/api/v1/resource/{ENTITY}",
        content=b"nope",
        headers={"content-type": "application/json"},
    )

    assert response.status_code == 400
    assert response.json()["type"] == "validation_error"


async def test_patch_requires_integer_version(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    document = (await _create(app)).json()

    for bad in ({}, {"company_name": "x"}, {"version": "1", "company_name": "x"}):
        response = await _request(
            app, "PATCH", f"/api/v1/resource/{ENTITY}/{document['id']}", json=bad
        )
        assert response.status_code == 400, bad


async def test_patch_rejects_unknown_and_read_only(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    document = (await _create(app)).json()

    unknown = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/{ENTITY}/{document['id']}",
        json={"version": 1, "bogus": 1},
    )
    assert unknown.status_code == 400

    locked = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/{ENTITY}/{document['id']}",
        json={"version": 1, "name": "COMP-99999"},
    )
    assert locked.status_code == 400
    assert any(error["field"] == "name" for error in locked.json()["errors"])


async def test_stale_version_returns_409_with_current(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    document = (await _create(app)).json()

    first = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/{ENTITY}/{document['id']}",
        json={"version": 1, "country": "FR"},
    )
    assert first.status_code == 200

    stale = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/{ENTITY}/{document['id']}",
        json={"version": 1, "country": "IT"},
    )
    assert stale.status_code == 409
    body = stale.json()
    assert body["type"] == "conflict"
    assert body["details"]["current_version"] == 2

    reread = await _request(app, "GET", f"/api/v1/resource/{ENTITY}/{document['id']}")
    assert reread.json()["country"] == "FR"


async def test_tenant_isolation(seed: dict[str, Any]) -> None:
    app_a = _app_for(seed["tenant_a"])
    app_b = _app_for(seed["tenant_b"])
    document = (await _create(app_a)).json()

    assert (
        await _request(app_b, "GET", f"/api/v1/resource/{ENTITY}/{document['id']}")
    ).status_code == 404

    listed = await _request(app_b, "GET", f"/api/v1/resource/{ENTITY}")
    assert listed.status_code == 200
    assert listed.json()["items"] == []

    patched = await _request(
        app_b,
        "PATCH",
        f"/api/v1/resource/{ENTITY}/{document['id']}",
        json={"version": 1, "country": "FR"},
    )
    assert patched.status_code == 404


async def test_list_pagination_with_tied_sort_values(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    for index in range(5):
        created = await _create(app, {"company_name": f"Paged {index}", "country": "TIED"})
        assert created.status_code == 201, created.text

    seen: list[str] = []
    cursor: str | None = None
    for _ in range(4):
        response = await _request(
            app,
            "GET",
            f"/api/v1/resource/{ENTITY}",
            params={"order_by": "country", "limit": 2, **({"cursor": cursor} if cursor else {})},
        )
        assert response.status_code == 200
        body = response.json()
        seen.extend(item["id"] for item in body["items"])
        cursor = body["next_cursor"]
        if cursor is None:
            break

    assert cursor is None
    assert len(seen) == 5
    assert len(set(seen)) == 5


async def test_list_filter_dsl(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    await _create(app, {"company_name": "Filter DE", "country": "DE"})
    await _create(app, {"company_name": "Filter FR", "country": "FR"})

    response = await _request(
        app,
        "GET",
        f"/api/v1/resource/{ENTITY}",
        params={"filters": json.dumps({"field": "country", "op": "=", "value": "DE"})},
    )
    assert response.status_code == 200
    items = response.json()["items"]
    assert len(items) == 1
    assert items[0]["company_name"] == "Filter DE"

    bad_field = await _request(
        app,
        "GET",
        f"/api/v1/resource/{ENTITY}",
        params={"filters": json.dumps({"field": "bogus", "op": "=", "value": "x"})},
    )
    assert bad_field.status_code == 400

    bad_json = await _request(app, "GET", f"/api/v1/resource/{ENTITY}", params={"filters": "nope"})
    assert bad_json.status_code == 400


async def test_list_fields_selection(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    await _create(app, {"company_name": "Fields", "country": "DE"})

    response = await _request(
        app, "GET", f"/api/v1/resource/{ENTITY}", params={"fields": "company_name"}
    )
    assert response.status_code == 200
    items = response.json()["items"]
    assert len(items) == 1
    assert set(items[0]) == {"id", "company_name"}

    unknown = await _request(app, "GET", f"/api/v1/resource/{ENTITY}", params={"fields": "bogus"})
    assert unknown.status_code == 400


async def test_list_cursor_mismatch_is_400(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    for name in ("Cursor A", "Cursor B"):
        created = await _create(app, {"company_name": name, "country": "DE"})
        assert created.status_code == 201, created.text

    first = await _request(
        app,
        "GET",
        f"/api/v1/resource/{ENTITY}",
        params={"order_by": "company_name", "limit": 1},
    )
    cursor = first.json()["next_cursor"]
    assert cursor is not None

    mismatched = await _request(
        app,
        "GET",
        f"/api/v1/resource/{ENTITY}",
        params={"order_by": "-company_name", "limit": 1, "cursor": cursor},
    )
    assert mismatched.status_code == 400

    garbage = await _request(
        app,
        "GET",
        f"/api/v1/resource/{ENTITY}",
        params={"order_by": "company_name", "limit": 1, "cursor": "bogus"},
    )
    assert garbage.status_code == 400


async def test_custom_field_write_and_read(seed: dict[str, Any]) -> None:
    admin = await _admin()
    try:
        await admin.execute(
            "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
            " VALUES ($1, $2, 'custom_field', $3::jsonb)",
            seed["tenant_a"]["tenant_id"],
            ENTITY,
            json.dumps({"name": "nickname", "type": "data", "label": "Nickname"}),
        )
        invalidate_all_cached()
        app = _app_for(seed["tenant_a"])
        created = await _create(app, {"company_name": "Nick", "nickname": "nick"})
        assert created.status_code == 201, created.text
        assert created.json()["nickname"] == "nick"

        read = await _request(app, "GET", f"/api/v1/resource/{ENTITY}/{created.json()['id']}")
        assert read.json()["nickname"] == "nick"

        listed = await _request(
            app,
            "GET",
            f"/api/v1/resource/{ENTITY}",
            params={"filters": json.dumps({"field": "nickname", "op": "=", "value": "nick"})},
        )
        assert len(listed.json()["items"]) == 1
    finally:
        await admin.execute("DELETE FROM meta.customization WHERE target = $1", ENTITY)
        invalidate_all_cached()
        await admin.close()


async def test_outbox_and_audit_rows_written(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    document = (await _create(app, {"company_name": "Audited"})).json()
    patched = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/{ENTITY}/{document['id']}",
        json={"version": 1, "country": "FR"},
    )
    assert patched.status_code == 200

    admin = await _admin()
    try:
        outbox = await admin.fetch(
            "SELECT event_type, document_id, payload FROM events.outbox"
            " WHERE tenant_id = $1 ORDER BY created_at",
            seed["tenant_a"]["tenant_id"],
        )
        assert [row["event_type"] for row in outbox] == [
            f"{ENTITY}.created",
            f"{ENTITY}.updated",
        ]
        assert all(row["document_id"] == UUID(document["id"]) for row in outbox)
        assert json.loads(outbox[0]["payload"])["values"]["company_name"] == "Audited"

        audit = await admin.fetch(
            "SELECT action FROM audit.change_log WHERE tenant_id = $1 AND document_id = $2"
            " ORDER BY created_at",
            seed["tenant_a"]["tenant_id"],
            UUID(document["id"]),
        )
        assert [row["action"] for row in audit] == ["insert", "update"]
    finally:
        await admin.close()


async def test_failing_hook_rolls_everything_back(seed: dict[str, Any]) -> None:
    async def _boom(doc: Any, ctx: Any) -> None:
        if isinstance(doc, dict) and doc.get("company_name") == "Doomed":
            raise ValidationError(
                "boom", field_errors=[{"field": "company_name", "message": "boom"}]
            )

    app = _app_for(seed["tenant_a"], _registries(hook=_boom))
    response = await _create(app, {"company_name": "Doomed"})

    assert response.status_code == 400

    admin = await _admin()
    try:
        companies = await admin.fetchval(
            "SELECT count(*) FROM core.company WHERE tenant_id = $1", seed["tenant_a"]["tenant_id"]
        )
        events = await admin.fetchval(
            "SELECT count(*) FROM events.outbox WHERE tenant_id = $1", seed["tenant_a"]["tenant_id"]
        )
        assert companies == 0
        assert events == 0
    finally:
        await admin.close()

    retry = await _create(app, {"company_name": "Second"})
    assert retry.status_code == 201, retry.text
    assert retry.json()["name"] == "COMP-00001"


async def test_controller_validate_runs_in_lifecycle(seed: dict[str, Any]) -> None:
    class Upper(Controller):
        async def validate(self) -> None:
            name = self.doc.get("company_name")
            if isinstance(name, str):
                self.doc["company_name"] = name.upper()

    app = _app_for(seed["tenant_a"], _registries(controller=Upper))
    created = await _create(app, {"company_name": "lower"})

    assert created.status_code == 201, created.text
    assert created.json()["company_name"] == "LOWER"
