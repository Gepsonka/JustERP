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

import asyncio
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
from erp_api.models import WriteSpec
from erp_api.resource import (
    _parse_order_by,
    data_violation_error,
    reraise_db_error,
    unique_conflict_error,
)
from erp_api.resource.filters import indexed_sort_fields
from erp_core import errors
from erp_core.controllers import Controller, ControllerRegistry
from erp_core.db import close_pool
from erp_core.deps import RequestContext, get_request_context
from erp_core.errors import ConflictError, IntegrationError, ValidationError
from erp_core.hooks import HookRegistry
from erp_core.metadata.compiler import (
    CompiledEntity,
    CompiledField,
    invalidate_all_cached,
)
from erp_core.registries import EngineRegistries
from erp_core.testing import create_identity_user, delete_identity_user
from fastapi import FastAPI
from scratch import delete_widget_rows, drop_widget, ensure_widget

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")

pytestmark = pytest.mark.db

ENTITY = "core.Company"
WIDGET = "t99.Widget"


async def _make_member(admin: asyncpg.Connection, tag: str) -> dict[str, UUID]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    role_id = uuid.uuid4()
    email = f"res10api-{tag}-{user_id.hex}@test.example"
    slug = f"r10api-{tag}-{tenant_id.hex[:12]}"
    await create_identity_user(admin, user_id, email)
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
    await ensure_widget(admin)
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
                await delete_widget_rows(admin, tenant["tenant_id"])
                await admin.execute(
                    "DELETE FROM core.naming_counter WHERE tenant_id = $1", tenant["tenant_id"]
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
                # Last: the audit triggers on role/user_role fire during
                # teardown, so their rows are cleaned up here too.
                await admin.execute(
                    "DELETE FROM audit.change_log WHERE tenant_id = $1", tenant["tenant_id"]
                )
            for tenant in (tenant_a, tenant_b):
                await delete_identity_user(admin, tenant["user_id"])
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


async def _create(
    app: FastAPI, body: dict[str, Any] | None = None, entity: str = ENTITY
) -> httpx.Response:
    if entity == ENTITY:
        default_body = {"company_name": "Acme"}
    elif entity == WIDGET:
        default_body = {"widget_name": "Acme"}
    else:
        default_body = {}
    return await _request(app, "POST", f"/api/v1/resource/{entity}", json=body or default_body)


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
        created = await _create(app, {"company_name": f"Paged {index}", "country": "HU"})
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


@pytest.mark.parametrize("order_by", [None, "country", "-company_name"])
async def test_list_pages_when_the_sort_field_is_not_selected(
    seed: dict[str, Any], order_by: str | None
) -> None:
    app = _app_for(seed["tenant_a"])
    names = {"Next A", "Next B", "Next C"}
    for name in names:
        assert (await _create(app, {"company_name": name, "country": "DE"})).status_code == 201

    params: dict[str, Any] = {"fields": "name", "limit": 1}
    if order_by is not None:
        params["order_by"] = order_by
    seen = []
    for _ in names:
        response = await _request(app, "GET", f"/api/v1/resource/{ENTITY}", params=params)
        assert response.status_code == 200, response.text
        body = response.json()
        # The sort value is only read for the cursor.
        assert [set(item) for item in body["items"]] == [{"id", "name"}]
        seen += [item["id"] for item in body["items"]]
        params["cursor"] = body["next_cursor"]
    assert body["next_cursor"] is None
    assert len(set(seen)) == 3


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

    # The number is taken after ``before_insert`` (issue #456), so a hook that
    # refuses the create there burns none.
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


def _widget_body(name: str, email: str | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {"widget_name": name, "status": "Lead"}
    if email is not None:
        body["email"] = email
    return body


async def test_duplicate_email_returns_409_with_documented_series_gap(
    seed: dict[str, Any],
) -> None:
    app = _app_for(seed["tenant_a"])
    first = await _create(app, _widget_body("A Corp", "dup@example.com"), entity=WIDGET)
    assert first.status_code == 201, first.text
    assert first.json()["name"] == "WDG-00001"

    duplicate = await _create(app, _widget_body("B Corp", "dup@example.com"), entity=WIDGET)
    assert duplicate.status_code == 409, duplicate.text
    body = duplicate.json()
    assert body["type"] == "conflict"
    assert body["details"]["constraint"] == "uq_widget_tenant_id_email"
    assert body["details"]["field"] == "email"
    assert body["errors"] == [
        {"field": "email", "code": "duplicate", "message": "This email is already in use."}
    ]
    assert "email" in body["detail"]
    assert WIDGET in body["detail"]

    admin = await _admin()
    try:
        count = await admin.fetchval(
            "SELECT count(*) FROM t99.widget WHERE tenant_id = $1", seed["tenant_a"]["tenant_id"]
        )
        assert count == 1
    finally:
        await admin.close()

    # Issue #27 default mode: the 409 rollback burns WDG-00002 in the separate
    # counter transaction, so the retry takes WDG-00003 (gaps allowed, ARCH §24).
    retry = await _create(app, _widget_body("C Corp", "other@example.com"), entity=WIDGET)
    assert retry.status_code == 201, retry.text
    assert retry.json()["name"] == "WDG-00003"


async def test_a_new_document_takes_its_number_after_before_insert(
    seed: dict[str, Any],
) -> None:
    """Whatever the hook locks is locked before the number, which can be a lock too (#456)."""
    seen: list[bool] = []

    async def refuse_the_first(doc: Any, ctx: Any) -> None:
        assert ctx.new_rows == {}
        seen.append("name" in doc)
        if len(seen) == 1:
            raise errors.ValidationError("not this one")

    hooks = HookRegistry()
    hooks.register(WIDGET, "before_insert", refuse_the_first)
    hooks.freeze(module_order=["core"])
    registries = EngineRegistries(
        controllers=ControllerRegistry(), hooks=hooks, order=("core",), dependencies={"core": ()}
    )
    app = _app_for(seed["tenant_a"], registries)

    refused = await _create(app, _widget_body("A Corp"), entity=WIDGET)
    assert refused.status_code == 400, refused.text
    created = await _create(app, _widget_body("A Corp"), entity=WIDGET)

    assert created.status_code == 201, created.text
    assert seen == [False, False]


async def test_a_hook_does_not_name_a_new_document(seed: dict[str, Any]) -> None:
    """The series does. Overwriting the hook's name in silence would hide the mistake."""

    async def name_it(doc: Any, ctx: Any) -> None:
        doc["name"] = "MINE-1"

    refused = await _create(_app_for(seed["tenant_a"], _registries(hook=name_it)))

    assert refused.status_code == 400, refused.text
    assert "names come from the naming series" in refused.json()["detail"]
    assert refused.json()["errors"][0]["field"] == "name"


async def test_concurrent_creates_never_duplicate_names(seed: dict[str, Any]) -> None:
    """30 concurrent widget creates through the API stay distinct (issue #27).

    Each request holds a request-pool connection while allocating its name;
    the dedicated naming pool keeps this from deadlocking (10 request-pool
    connections would otherwise starve 30 concurrent creates).
    """
    app = _app_for(seed["tenant_a"])

    async def _create_one(index: int) -> str:
        response = await _create(app, _widget_body(f"Load {index:02d}"), entity=WIDGET)
        assert response.status_code == 201, response.text
        name = response.json()["name"]
        assert isinstance(name, str)
        return name

    names = await asyncio.wait_for(asyncio.gather(*(_create_one(index) for index in range(30))), 60)
    assert len(set(names)) == 30


async def test_patch_duplicate_email_returns_409_unchanged(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    alpha = (await _create(app, _widget_body("Alpha", "alpha@example.com"), entity=WIDGET)).json()
    beta = (await _create(app, _widget_body("Beta", "beta@example.com"), entity=WIDGET)).json()

    conflicted = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/{WIDGET}/{beta['id']}",
        json={"version": beta["version"], "email": "alpha@example.com"},
    )
    assert conflicted.status_code == 409
    assert conflicted.json()["details"]["constraint"] == "uq_widget_tenant_id_email"
    assert conflicted.json()["details"]["field"] == "email"
    assert conflicted.json()["errors"] == [
        {
            "field": "email",
            "code": "duplicate",
            "message": "This email is already in use.",
        }
    ]

    reread = await _request(app, "GET", f"/api/v1/resource/{WIDGET}/{beta['id']}")
    assert reread.status_code == 200
    assert reread.json()["email"] == "beta@example.com"
    assert reread.json()["version"] == beta["version"]
    assert alpha["version"] == 1


def test_unique_conflict_names_single_field() -> None:
    conflict = unique_conflict_error(
        "t99.Widget",
        "customer_tenant_id_name_key",
        ["tenant_id", "name"],
        {"customer_name", "name", "email", "status"},
    )
    assert conflict.details["constraint"] == "customer_tenant_id_name_key"
    assert conflict.details["field"] == "name"
    assert conflict.field_errors == [
        {"field": "name", "code": "duplicate", "message": "already exists"}
    ]
    assert "name" in str(conflict)


def test_unique_conflict_derives_expression_field_from_name() -> None:
    conflict = unique_conflict_error(
        "t99.Widget",
        "uq_widget_tenant_id_email",
        ["tenant_id", None],
        {"customer_name", "email", "status"},
    )
    assert "email" in str(conflict)
    assert conflict.details["constraint"] == "uq_widget_tenant_id_email"
    assert conflict.details["field"] == "email"
    assert conflict.field_errors == [
        {"field": "email", "code": "duplicate", "message": "already exists"}
    ]


def test_unique_conflict_generic_when_untellable() -> None:
    conflict = unique_conflict_error(
        "core.Company", "mystery_idx", ["tenant_id", None], {"company_name"}
    )
    assert "duplicate" in str(conflict).lower()
    assert conflict.details["constraint"] == "mystery_idx"
    assert "field" not in conflict.details
    assert conflict.field_errors == []


def test_data_violation_error_with_and_without_column() -> None:
    with_column = data_violation_error("t99.Widget", column="status")
    assert with_column.field_errors == [
        {"field": "status", "code": "invalid", "message": "rejected by the database"}
    ]
    generic = data_violation_error("t99.Widget", column=None)
    assert generic.field_errors == [
        {"field": "body", "code": "invalid", "message": "rejected by the database"}
    ]


def test_reraise_db_error_keeps_trigger_messages() -> None:
    with pytest.raises(ValidationError) as raised:
        reraise_db_error(
            "payments.BankStatementLine",
            asyncpg.RaiseError("[user-facing] Matched bank statement lines are locked"),
            unique_columns={},
            field_names=set(),
        )
    assert "Matched bank statement lines are locked" in str(raised.value)
    assert raised.value.field_errors[0]["message"] == "Matched bank statement lines are locked"


def test_unmarked_trigger_messages_are_not_exposed() -> None:
    with pytest.raises(ValidationError) as raised:
        reraise_db_error(
            "t99.Widget",
            asyncpg.RaiseError("role 123 belongs to tenant 456, cannot be changed"),
            unique_columns={},
            field_names=set(),
        )
    assert "tenant 456" not in str(raised.value)
    assert raised.value.field_errors[0]["message"] == "rejected by the database"


@pytest.mark.parametrize("kind", [asyncpg.UniqueViolationError, asyncpg.NotNullViolationError])
def test_reraise_db_error_logs_no_row_values(
    kind: type[asyncpg.PostgresError], caplog: pytest.LogCaptureFixture
) -> None:
    error = kind('violates "uq_widget_email"')
    error.detail = "Key (email)=(jane@example.com) already exists."
    with pytest.raises((ConflictError, ValidationError)):
        reraise_db_error("t99.Widget", error, unique_columns={}, field_names=set())

    assert "uq_widget_email" in caplog.text
    assert "jane@" not in caplog.text


def test_reraise_db_error_maps_and_passes_through() -> None:
    with pytest.raises(ConflictError):
        reraise_db_error(
            "t99.Widget",
            asyncpg.UniqueViolationError("duplicate key value violates unique constraint"),
            unique_columns={},
            field_names={"email"},
        )
    with pytest.raises(ValidationError):
        reraise_db_error(
            "t99.Widget",
            asyncpg.CheckViolationError("failing row contains bad status"),
            unique_columns={},
            field_names=set(),
        )
    with pytest.raises(RuntimeError, match="boom"):
        reraise_db_error("t99.Widget", RuntimeError("boom"), unique_columns={}, field_names=set())


def test_parse_order_by_rejects_hostile_column() -> None:
    entity = CompiledEntity(
        key="t.T",
        module="t",
        table="t.t",
        label="T",
        metadata_version=1,
        fields=[CompiledField(name="ok", type="data", label="Ok", storage="column", module="t")],
    )
    spec = WriteSpec(entity)
    for hostile in ('a"b', "a b", "a;drop"):
        spec.column_fields.append(hostile)
        spec.field_types[hostile] = "text"
        with pytest.raises(IntegrationError):
            _parse_order_by(spec, hostile)


def _indexed_sort_spec() -> WriteSpec:
    """Scratch entity with list-view, search and custom fields (issue #173)."""
    entity = CompiledEntity(
        key="t.Sortable",
        module="t",
        table="t.sortable",
        label="Sortable",
        metadata_version=1,
        search_fields=["title"],
        fields=[
            CompiledField(
                name="title",
                type="data",
                label="Title",
                storage="column",
                module="t",
                in_list_view=True,
            ),
            CompiledField(
                name="notes",
                type="text",
                label="Notes",
                storage="column",
                module="t",
            ),
            CompiledField(
                name="score",
                type="int",
                label="Score",
                storage="column",
                module="t",
                in_list_view=True,
            ),
            CompiledField(
                name="tier",
                type="data",
                label="Tier",
                storage="custom",
                module="t",
                in_filter=True,
            ),
        ],
    )
    return WriteSpec(entity)


def test_indexed_sort_fields_lists_only_index_backed_columns() -> None:
    assert indexed_sort_fields(_indexed_sort_spec()) == [
        "id",
        "modified_at",
        "name",
        "score",
        "title",
    ]


def test_parse_order_by_allows_indexed_list_view_columns() -> None:
    spec = _indexed_sort_spec()
    assert _parse_order_by(spec, "title")[0] == "title"
    assert _parse_order_by(spec, "-score")[0:2] == ("score", "desc")
    # Unindexed columns stay sortable (ADR 0006 §2): the access-path indexes
    # make the hot paths fast without breaking the contract.
    assert _parse_order_by(spec, "notes")[0] == "notes"


def test_parse_order_by_unknown_field_lists_indexed_sorts() -> None:
    with pytest.raises(
        ValidationError, match="Indexed sort fields: id, modified_at, name, score, title"
    ):
        _parse_order_by(_indexed_sort_spec(), "nope")


def test_parse_order_by_custom_sort_mentions_index_path() -> None:
    with pytest.raises(ValidationError, match="no per-tenant index covers custom-field sorts"):
        _parse_order_by(_indexed_sort_spec(), "custom.tier")


async def test_value_error_hook_is_400_and_rolls_back(seed: dict[str, Any]) -> None:
    """Issue #192: a bare ``ValueError`` from a hook maps to 400, not 500."""

    async def _bad(doc: Any, ctx: Any) -> None:
        if isinstance(doc, dict) and doc.get("company_name") == "Bad":
            raise ValueError("bad company name")

    app = _app_for(seed["tenant_a"], _registries(hook=_bad, event="validate"))
    response = await _create(app, {"company_name": "Bad"})

    assert response.status_code == 400, response.text
    body = response.json()
    assert body["type"] == "validation_error"
    assert body["title"] == "Invalid request"
    assert body["detail"] == "bad company name"

    admin = await _admin()
    try:
        companies = await admin.fetchval(
            "SELECT count(*) FROM core.company WHERE tenant_id = $1", seed["tenant_a"]["tenant_id"]
        )
        assert companies == 0
    finally:
        await admin.close()


async def test_non_value_error_hook_stays_500(seed: dict[str, Any]) -> None:
    """Issue #192: only ``ValueError`` maps; anything else still escapes as a 500."""

    async def _boom(doc: Any, ctx: Any) -> None:
        raise RuntimeError("boom")

    app = _app_for(seed["tenant_a"], _registries(hook=_boom, event="validate"))
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(f"/api/v1/resource/{ENTITY}", json={"company_name": "Bad"})
    assert response.status_code == 500, response.text
