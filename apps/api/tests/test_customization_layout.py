"""Tests for the form-layout and field-override customization API (issue #41).

``GET/POST/PATCH/DELETE`` for ``view_patch`` rows (one per view) and
``property_override`` rows (one per field+property), plus the preview
endpoint (dry run, never persists), the orphan report with discard and
re-point, and the tighten-only write gate. Runs against the branch stack
with per-test tenants; everything seeded is deleted afterwards.
"""

from __future__ import annotations

import os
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
from erp_core.metadata.customizations import refresh_orphan_flags
from erp_core.testing import delete_identity_user, record_published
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
FORM_VIEW = f"{ENTITY}.form"
LIST_VIEW = f"{ENTITY}.list"


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
    from erp_core.db import close_pool

    yield
    await close_pool()


@pytest_asyncio.fixture
async def seed() -> AsyncIterator[dict[str, Any]]:
    from test_customization import _admin, _make_member

    admin = await asyncpg.connect(ADMIN_DSN)
    await ensure_widget(admin)
    tenant_a = await _make_member(admin, "lay-a")
    tenant_b = await _make_member(admin, "lay-b")
    await enable_modules(admin, tenant_a["tenant_id"])
    await enable_modules(admin, tenant_b["tenant_id"])
    try:
        yield {"tenant_a": tenant_a, "tenant_b": tenant_b, "admin": _admin}
    finally:
        try:
            await admin.execute(
                "DELETE FROM meta.customization WHERE target = $1 OR target LIKE $1 || '.%'",
                ENTITY,
            )
            await admin.execute("DELETE FROM meta.view WHERE entity_key = $1", ENTITY)
            await admin.execute(
                "UPDATE meta.field SET is_active = true WHERE entity_key = $1", ENTITY
            )
            for tenant in (tenant_a, tenant_b):
                await delete_widget_rows(admin, tenant["tenant_id"])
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


async def _admin_conn(tenant_id: UUID | None = None) -> asyncpg.Connection:
    from test_customization import _admin

    return await _admin(tenant_id)


def _hide_phone_ops() -> list[dict[str, Any]]:
    return [{"op": "hide", "ref": "f_phone"}]


async def _view_layout(app: FastAPI, view: str = "form") -> dict[str, Any]:
    response = await _request(app, "GET", f"/api/v1/meta/{ENTITY}/views/{view}")
    assert response.status_code == 200, response.text
    payload: dict[str, Any] = response.json()
    return payload


def _layout_ids(layout: list[Any]) -> list[str]:
    found: list[str] = []

    def _walk(nodes: list[Any]) -> None:
        for node in nodes:
            if not isinstance(node, dict):
                continue
            for key, value in node.items():
                if key not in ("id", "children") and isinstance(value, dict):
                    child_id = value.get("id")
                    if isinstance(child_id, str):
                        found.append(child_id)
                    if isinstance(value.get("children"), list):
                        _walk(value["children"])
            children = node.get("children")
            if isinstance(children, list):
                _walk(children)

    _walk(layout)
    return found


def _hidden_ids(layout: list[Any]) -> list[str]:
    hidden: list[str] = []

    def _walk(nodes: list[Any]) -> None:
        for node in nodes:
            if not isinstance(node, dict):
                continue
            for key, value in node.items():
                if key not in ("id", "children") and isinstance(value, dict):
                    child_id = value.get("id")
                    if value.get("hidden") is True and isinstance(child_id, str):
                        hidden.append(child_id)
                    if isinstance(value.get("children"), list):
                        _walk(value["children"])
            children = node.get("children")
            if isinstance(children, list):
                _walk(children)

    _walk(layout)
    return hidden


async def test_view_patch_round_trip_moves_etag(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    before = await _request(app, "GET", f"/api/v1/meta/{ENTITY}")
    assert before.status_code == 200, before.text
    etag_before = before.headers.get("etag")

    async with record_published(ADMIN_DSN, "meta_changed") as published:
        created = await _request(
            app,
            "POST",
            f"/api/v1/meta/{ENTITY}/view-patches",
            json={"view": "form", "operations": _hide_phone_ops()},
        )
        # The customization write evicts this tenant's entity in every
        # process, after the request commits (issue #361).
        tenant_scope = {"tenant_id": str(seed["tenant_a"]["tenant_id"]), "entity_key": ENTITY}
        await published.wait_for(
            lambda message: {k: message.json()[k] for k in tenant_scope} == tenant_scope
        )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["view"] == "form"
    assert body["target"] == FORM_VIEW
    assert body["operations"] == _hide_phone_ops()

    after = await _request(app, "GET", f"/api/v1/meta/{ENTITY}")
    assert after.status_code == 200, after.text
    assert after.headers.get("etag") != etag_before

    layout = (await _view_layout(app))["layout"]
    assert "f_phone" in _hidden_ids(layout)

    listed = await _request(app, "GET", f"/api/v1/meta/{ENTITY}/customizations?kind=view_patch")
    assert listed.status_code == 200, listed.text
    assert [item["target"] for item in listed.json()] == [FORM_VIEW]


async def test_view_patch_writes_need_tenant_admin(seed: dict[str, Any]) -> None:
    member = _app_for(seed["tenant_a"], roles=("Sales User",))
    for method, path, payload in [
        (
            "POST",
            f"/api/v1/meta/{ENTITY}/view-patches",
            {"view": "form", "operations": _hide_phone_ops()},
        ),
        ("PATCH", f"/api/v1/meta/{ENTITY}/view-patches/form", {"operations": _hide_phone_ops()}),
        ("DELETE", f"/api/v1/meta/{ENTITY}/view-patches/form", None),
        (
            "POST",
            f"/api/v1/meta/{ENTITY}/property-overrides",
            {"field": "phone", "property": "label", "value": "Phone x"},
        ),
        (
            "POST",
            f"/api/v1/meta/{ENTITY}/customizations/preview",
            {"kind": "view_patch", "view": "form", "operations": _hide_phone_ops()},
        ),
    ]:
        response = (
            await _request(member, method, path, json=payload)
            if payload
            else await _request(member, method, path)
        )
        assert response.status_code == 403, (method, path, response.text)


async def test_view_patch_rejects_bad_view_and_ops(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    unknown_view = await _request(
        app,
        "POST",
        f"/api/v1/meta/{ENTITY}/view-patches",
        json={"view": "kanban", "operations": _hide_phone_ops()},
    )
    assert unknown_view.status_code == 400, unknown_view.text

    foreign_view = await _request(
        app,
        "POST",
        f"/api/v1/meta/{ENTITY}/view-patches",
        json={"view": "other.Thing.form", "operations": _hide_phone_ops()},
    )
    assert foreign_view.status_code == 400, foreign_view.text

    unknown_ref = await _request(
        app,
        "POST",
        f"/api/v1/meta/{ENTITY}/view-patches",
        json={"view": "form", "operations": [{"op": "hide", "ref": "f_nope"}]},
    )
    assert unknown_ref.status_code == 400, unknown_ref.text

    unknown_op = await _request(
        app,
        "POST",
        f"/api/v1/meta/{ENTITY}/view-patches",
        json={"view": "form", "operations": [{"op": "explode", "ref": "f_phone"}]},
    )
    assert unknown_op.status_code == 400, unknown_op.text

    empty_ops = await _request(
        app,
        "POST",
        f"/api/v1/meta/{ENTITY}/view-patches",
        json={"view": "form", "operations": []},
    )
    assert empty_ops.status_code == 400, empty_ops.text


async def test_view_patch_duplicate_update_reset(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    first = await _request(
        app,
        "POST",
        f"/api/v1/meta/{ENTITY}/view-patches",
        json={"view": "form", "operations": _hide_phone_ops()},
    )
    assert first.status_code == 201, first.text

    duplicate = await _request(
        app,
        "POST",
        f"/api/v1/meta/{ENTITY}/view-patches",
        json={"view": "form", "operations": _hide_phone_ops()},
    )
    assert duplicate.status_code == 400, duplicate.text

    rename_ops = [
        {"op": "hide", "ref": "f_phone"},
        {"op": "set_props", "ref": "f_email", "props": {"label": "Work email"}},
        {"op": "move", "ref": "f_email", "target": "f_widget_name", "position": "before"},
    ]
    updated = await _request(
        app, "PATCH", f"/api/v1/meta/{ENTITY}/view-patches/form", json={"operations": rename_ops}
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["operations"] == rename_ops
    # The move compiles through the real patch engine: f_email now leads.
    moved_layout = (await _view_layout(app))["layout"]
    moved_ids = _layout_ids(moved_layout)
    assert moved_ids.index("f_email") < moved_ids.index("f_widget_name")

    missing_update = await _request(
        app,
        "PATCH",
        f"/api/v1/meta/{ENTITY}/view-patches/list",
        json={"operations": _hide_phone_ops()},
    )
    assert missing_update.status_code == 404, missing_update.text

    reset = await _request(app, "DELETE", f"/api/v1/meta/{ENTITY}/view-patches/form")
    assert reset.status_code == 204, reset.text
    layout = (await _view_layout(app))["layout"]
    assert _hidden_ids(layout) == []

    reset_again = await _request(app, "DELETE", f"/api/v1/meta/{ENTITY}/view-patches/form")
    assert reset_again.status_code == 404, reset_again.text


async def test_view_patch_tenant_isolation(seed: dict[str, Any]) -> None:
    app_a = _app_for(seed["tenant_a"])
    app_b = _app_for(seed["tenant_b"])
    created = await _request(
        app_a,
        "POST",
        f"/api/v1/meta/{ENTITY}/view-patches",
        json={"view": "form", "operations": _hide_phone_ops()},
    )
    assert created.status_code == 201, created.text

    listed_b = await _request(app_b, "GET", f"/api/v1/meta/{ENTITY}/customizations")
    assert listed_b.status_code == 200, listed_b.text
    assert listed_b.json() == []

    layout_b = (await _view_layout(app_b))["layout"]
    assert _hidden_ids(layout_b) == []

    reset_b = await _request(app_b, "DELETE", f"/api/v1/meta/{ENTITY}/view-patches/form")
    assert reset_b.status_code == 404, reset_b.text


async def test_property_override_round_trip_and_tightening(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    created = await _request(
        app,
        "POST",
        f"/api/v1/meta/{ENTITY}/property-overrides",
        json={"field": "phone", "property": "label", "value": "Contact phone"},
    )
    assert created.status_code == 201, created.text
    assert created.json()["value"] == "Contact phone"

    meta = (await _request(app, "GET", f"/api/v1/meta/{ENTITY}")).json()
    phone = next(field for field in meta["fields"] if field["name"] == "phone")
    assert phone["label"] == "Contact phone"

    tighten = await _request(
        app,
        "POST",
        f"/api/v1/meta/{ENTITY}/property-overrides",
        json={"field": "email", "property": "required", "value": True},
    )
    assert tighten.status_code == 201, tighten.text

    loosen = await _request(
        app,
        "POST",
        f"/api/v1/meta/{ENTITY}/property-overrides",
        json={"field": "widget_name", "property": "required", "value": False},
    )
    assert loosen.status_code == 400, loosen.text

    unlock = await _request(
        app,
        "POST",
        f"/api/v1/meta/{ENTITY}/property-overrides",
        json={"field": "phone", "property": "read_only", "value": True},
    )
    assert unlock.status_code == 201, unlock.text

    relock = await _request(
        app,
        "PATCH",
        f"/api/v1/meta/{ENTITY}/property-overrides/phone/read_only",
        json={"value": False},
    )
    # False equals the module base, so the update is a no-op, not a loosening (§8
    # compares against the module constraint, not the tenant's own lock).
    assert relock.status_code == 200, relock.text

    unlock_row = await _request(
        app, "DELETE", f"/api/v1/meta/{ENTITY}/property-overrides/phone/read_only"
    )
    assert unlock_row.status_code == 204, unlock_row.text

    structural = await _request(
        app,
        "POST",
        f"/api/v1/meta/{ENTITY}/property-overrides",
        json={"field": "phone", "property": "type", "value": "text"},
    )
    assert structural.status_code == 400, structural.text

    unknown_prop = await _request(
        app,
        "POST",
        f"/api/v1/meta/{ENTITY}/property-overrides",
        json={"field": "phone", "property": "help_text", "value": "Hi"},
    )
    assert unknown_prop.status_code == 400, unknown_prop.text

    unknown_field = await _request(
        app,
        "POST",
        f"/api/v1/meta/{ENTITY}/property-overrides",
        json={"field": "nope", "property": "label", "value": "Nope"},
    )
    assert unknown_field.status_code == 400, unknown_field.text

    duplicate = await _request(
        app,
        "POST",
        f"/api/v1/meta/{ENTITY}/property-overrides",
        json={"field": "phone", "property": "label", "value": "Other"},
    )
    assert duplicate.status_code == 400, duplicate.text


async def test_property_override_rejects_custom_fields(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    created = await _request(
        app,
        "POST",
        f"/api/v1/meta/{ENTITY}/custom-fields",
        json={"name": "vip", "type": "check", "label": "VIP"},
    )
    assert created.status_code == 201, created.text

    override = await _request(
        app,
        "POST",
        f"/api/v1/meta/{ENTITY}/property-overrides",
        json={"field": "vip", "property": "label", "value": "Very VIP"},
    )
    assert override.status_code == 400, override.text


async def test_property_override_update_delete(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    created = await _request(
        app,
        "POST",
        f"/api/v1/meta/{ENTITY}/property-overrides",
        json={"field": "phone", "property": "in_list_view", "value": True},
    )
    assert created.status_code == 201, created.text

    updated = await _request(
        app,
        "PATCH",
        f"/api/v1/meta/{ENTITY}/property-overrides/phone/in_list_view",
        json={"value": False},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["value"] is False

    missing = await _request(
        app,
        "PATCH",
        f"/api/v1/meta/{ENTITY}/property-overrides/phone/required",
        json={"value": True},
    )
    assert missing.status_code == 404, missing.text

    deleted = await _request(
        app, "DELETE", f"/api/v1/meta/{ENTITY}/property-overrides/phone/in_list_view"
    )
    assert deleted.status_code == 204, deleted.text

    deleted_again = await _request(
        app, "DELETE", f"/api/v1/meta/{ENTITY}/property-overrides/phone/in_list_view"
    )
    assert deleted_again.status_code == 404, deleted_again.text


async def test_preview_does_not_persist(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    preview = await _request(
        app,
        "POST",
        f"/api/v1/meta/{ENTITY}/customizations/preview",
        json={"kind": "view_patch", "view": "form", "operations": _hide_phone_ops()},
    )
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert body["view"] == "form"
    assert "f_phone" in _hidden_ids(body["layout"])

    field_preview = await _request(
        app,
        "POST",
        f"/api/v1/meta/{ENTITY}/customizations/preview",
        json={
            "kind": "property_override",
            "field": "phone",
            "property": "label",
            "value": "Preview label",
        },
    )
    assert field_preview.status_code == 200, field_preview.text
    assert field_preview.json()["compiled_field"]["label"] == "Preview label"

    bad_preview = await _request(
        app,
        "POST",
        f"/api/v1/meta/{ENTITY}/customizations/preview",
        json={
            "kind": "view_patch",
            "view": "form",
            "operations": [{"op": "hide", "ref": "f_nope"}],
        },
    )
    assert bad_preview.status_code == 400, bad_preview.text

    listed = await _request(app, "GET", f"/api/v1/meta/{ENTITY}/customizations")
    assert listed.status_code == 200, listed.text
    assert listed.json() == []
    layout = (await _view_layout(app))["layout"]
    assert _hidden_ids(layout) == []


async def test_orphan_report_discard_and_repoint(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    created = await _request(
        app,
        "POST",
        f"/api/v1/meta/{ENTITY}/property-overrides",
        json={"field": "phone", "property": "label", "value": "Orphan me"},
    )
    assert created.status_code == 201, created.text
    row_id = created.json()["id"]

    admin = await _admin_conn(seed["tenant_a"]["tenant_id"])
    try:
        await admin.execute(
            "UPDATE meta.field SET is_active = false WHERE entity_key = $1 AND fieldname = $2",
            ENTITY,
            "phone",
        )
        invalidate_all_cached()
        report = await refresh_orphan_flags(admin)
    finally:
        await admin.close()
    assert any(entry["kind"] == "property_override" for entry in report["orphaned"]), report

    orphans = await _request(app, "GET", f"/api/v1/meta/{ENTITY}/orphans")
    assert orphans.status_code == 200, orphans.text
    items = orphans.json()
    assert len(items) == 1
    assert items[0]["id"] == row_id
    assert items[0]["orphaned"] is True
    assert items[0]["orphan_reason"]

    bad_repoint = await _request(
        app,
        "POST",
        f"/api/v1/meta/{ENTITY}/customizations/{row_id}/repoint",
        json={"field": "nope"},
    )
    assert bad_repoint.status_code == 400, bad_repoint.text

    repointed = await _request(
        app,
        "POST",
        f"/api/v1/meta/{ENTITY}/customizations/{row_id}/repoint",
        json={"field": "email"},
    )
    assert repointed.status_code == 200, repointed.text
    assert repointed.json()["orphaned"] is False

    meta = (await _request(app, "GET", f"/api/v1/meta/{ENTITY}")).json()
    email = next(field for field in meta["fields"] if field["name"] == "email")
    assert email["label"] == "Orphan me"

    second = await _request(
        app,
        "POST",
        f"/api/v1/meta/{ENTITY}/property-overrides",
        json={"field": "notes", "property": "label", "value": "Drop me"},
    )
    assert second.status_code == 201, second.text
    admin = await _admin_conn(seed["tenant_a"]["tenant_id"])
    try:
        await admin.execute(
            "UPDATE meta.field SET is_active = false WHERE entity_key = $1 AND fieldname = $2",
            ENTITY,
            "notes",
        )
        invalidate_all_cached()
        await refresh_orphan_flags(admin)
    finally:
        await admin.close()
    second_id = second.json()["id"]
    discarded = await _request(app, "DELETE", f"/api/v1/meta/{ENTITY}/customizations/{second_id}")
    assert discarded.status_code == 204, discarded.text

    orphans_after = await _request(app, "GET", f"/api/v1/meta/{ENTITY}/orphans")
    assert orphans_after.status_code == 200, orphans_after.text
    assert orphans_after.json() == []


async def test_view_patch_repoint_to_live_view(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    admin = await _admin_conn(seed["tenant_a"]["tenant_id"])
    try:
        await admin.execute(
            "INSERT INTO meta.view (key, entity_key, view_type, module, layout)"
            " VALUES ($1, $2, 'form', 't99', $3::jsonb)",
            FORM_VIEW,
            ENTITY,
            '[{"section": {"id": "sec_main", "columns": 2}, "children": ['
            '{"field": {"id": "f_widget_name", "field": "widget_name"}}, '
            '{"field": {"id": "f_phone", "field": "phone"}}]}]',
        )
        await admin.execute(
            "INSERT INTO meta.view (key, entity_key, view_type, module, layout)"
            " VALUES ($1, $2, 'list', 't99', $3::jsonb)",
            LIST_VIEW,
            ENTITY,
            '[{"table": {"id": "tbl_main"}, "children": ['
            '{"column": {"id": "f_phone", "field": "phone"}}]}]',
        )
    finally:
        await admin.close()
    invalidate_all_cached()

    created = await _request(
        app,
        "POST",
        f"/api/v1/meta/{ENTITY}/view-patches",
        json={"view": "form", "operations": _hide_phone_ops()},
    )
    assert created.status_code == 201, created.text
    row_id = created.json()["id"]

    admin = await _admin_conn(seed["tenant_a"]["tenant_id"])
    try:
        await admin.execute("UPDATE meta.view SET is_active = false WHERE key = $1", FORM_VIEW)
        invalidate_all_cached()
        await refresh_orphan_flags(admin)
    finally:
        await admin.close()

    orphans = await _request(app, "GET", f"/api/v1/meta/{ENTITY}/orphans")
    assert orphans.status_code == 200, orphans.text
    assert [item["id"] for item in orphans.json()] == [row_id]

    repointed = await _request(
        app,
        "POST",
        f"/api/v1/meta/{ENTITY}/customizations/{row_id}/repoint",
        json={"target": "list"},
    )
    assert repointed.status_code == 200, repointed.text
    assert repointed.json()["target"] == LIST_VIEW

    discarded = await _request(app, "DELETE", f"/api/v1/meta/{ENTITY}/customizations/{row_id}")
    assert discarded.status_code == 204, discarded.text


async def test_view_patch_write_is_audited(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    created = await _request(
        app,
        "POST",
        f"/api/v1/meta/{ENTITY}/view-patches",
        json={"view": "form", "operations": _hide_phone_ops()},
    )
    assert created.status_code == 201, created.text

    admin = await _admin_conn(seed["tenant_a"]["tenant_id"])
    try:
        row = await admin.fetchrow(
            "SELECT id FROM audit.change_log WHERE tenant_id = $1"
            " AND entity = $2 ORDER BY created_at DESC LIMIT 1",
            seed["tenant_a"]["tenant_id"],
            "meta.customization",
        )
    finally:
        await admin.close()
    assert row is not None, "expected an audit row for the view-patch write"
