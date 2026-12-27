"""Tenant configuration endpoints (issues #106, #224).

Owned by the optional ``config_as_code`` module: ``GET /api/v1/config/export``
and ``POST /api/v1/config/plan|apply`` run against the shared local database
with per-test tenants (each with the module enabled); everything seeded is
deleted afterwards. The suite covers the Tenant Admin write gate,
export/plan/apply round-trips across tenants, schema and size rejection of
hostile documents, secret references that never leak, and tenant isolation
(one tenant can never export or apply another's — the tenant always comes
from the request context).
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
from cryptography.fernet import Fernet
from erp_core.db import close_pool
from erp_core.deps import RequestContext, get_request_context
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.testing import (
    clear_module_enabled_cache,
    create_app,
    create_identity_user,
    delete_identity_user,
)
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

WIDGET = "t99.Widget"
SECRET_VAR = "WEBHOOK_SECRET_WH_API"


def _config_doc() -> dict[str, Any]:
    """Minimal valid document: a role, a custom field, and an enabled module."""
    return {
        "format_version": 1,
        "kinds": {
            "roles": [{"name": "Support", "description": "Support desk"}],
            "customizations": [
                {
                    "target": WIDGET,
                    "kind": "custom_field",
                    "payload": {"name": "x_note", "type": "data", "label": "Note"},
                }
            ],
            "modules": [{"module": "t99"}],
        },
    }


async def _make_member(admin: asyncpg.Connection, tag: str, *, role: str) -> dict[str, UUID]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    role_id = uuid.uuid4()
    email = f"cfg106api-{tag}-{user_id.hex}@test.example"
    slug = f"cfg106api-{tag}-{tenant_id.hex[:12]}"
    await create_identity_user(admin, user_id, email)
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"CFG106 API {tag}",
        slug,
    )
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
    )
    await admin.execute(
        "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, $3)",
        role_id,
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


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
    yield
    await close_pool()


@pytest_asyncio.fixture
async def seed() -> AsyncIterator[dict[str, Any]]:
    admin = await asyncpg.connect(ADMIN_DSN)
    await ensure_widget(admin)
    await admin.execute(
        "INSERT INTO meta.installed_module (name, version, state)"
        " VALUES ('t99', '1.0.0', 'installed')"
        " ON CONFLICT (name) DO UPDATE SET state = 'installed'"
    )
    tenant_a = await _make_member(admin, "a", role="Tenant Admin")
    tenant_b = await _make_member(admin, "b", role="Tenant Admin")
    tenant_plain = await _make_member(admin, "c", role="Employee")
    await enable_modules(admin, tenant_a["tenant_id"])
    await enable_modules(admin, tenant_b["tenant_id"])
    for tenant in (tenant_a, tenant_b, tenant_plain):
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state)"
            " VALUES ($1, 'config_as_code', 'enabled')",
            tenant["tenant_id"],
        )
    clear_module_enabled_cache()
    try:
        yield {"tenant_a": tenant_a, "tenant_b": tenant_b, "tenant_plain": tenant_plain}
    finally:
        try:
            for tenant in (tenant_a, tenant_b, tenant_plain):
                await admin.execute(
                    "DELETE FROM meta.customization WHERE tenant_id = $1", tenant["tenant_id"]
                )
                await admin.execute(
                    "DELETE FROM webhooks.webhook_secret WHERE tenant_id = $1", tenant["tenant_id"]
                )
                await admin.execute(
                    "DELETE FROM webhooks.webhook_subscription WHERE tenant_id = $1",
                    tenant["tenant_id"],
                )
                await delete_widget_rows(admin, tenant["tenant_id"])
                await disable_modules(admin, tenant["tenant_id"])
                await admin.execute("DELETE FROM meta.installed_module WHERE name = 't99'")
                await admin.execute(
                    "DELETE FROM core.role WHERE tenant_id = $1 AND name = 'Support'",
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
            for tenant in (tenant_a, tenant_b, tenant_plain):
                await delete_identity_user(admin, tenant["user_id"])
        finally:
            await drop_widget(admin)
            invalidate_all_cached()
            await admin.close()


def _ctx_for(
    member: dict[str, UUID], *, roles: tuple[str, ...] = ("Tenant Admin",)
) -> RequestContext:
    return RequestContext(
        user_id=str(member["user_id"]),
        tenant_id=str(member["tenant_id"]),
        roles=roles,
        platform_admin=False,
        principal_type="user",
        scopes=(),
    )


def _app_for(member: dict[str, UUID], *, roles: tuple[str, ...] = ("Tenant Admin",)) -> FastAPI:
    app = create_app()

    def _override() -> RequestContext:
        return _ctx_for(member, roles=roles)

    app.dependency_overrides[get_request_context] = _override
    return app


def _role_names(document: dict[str, Any]) -> list[str]:
    return [str(item["data"]["name"]) for item in document["kinds"].get("roles", [])]


async def test_export_lists_only_own_config(seed: dict[str, Any]) -> None:
    """Tenant A's export carries A's role and field; B's export has neither."""
    transport_a = httpx.ASGITransport(app=_app_for(seed["tenant_a"]))
    transport_b = httpx.ASGITransport(app=_app_for(seed["tenant_b"]))
    async with (
        httpx.AsyncClient(transport=transport_a, base_url="http://test") as client_a,
        httpx.AsyncClient(transport=transport_b, base_url="http://test") as client_b,
    ):
        applied = await client_a.post("/api/v1/config/apply", json=_config_doc())
        assert applied.status_code == 200, applied.text
        assert applied.json()["ok"] is True
        export_a = await client_a.get("/api/v1/config/export")
        export_b = await client_b.get("/api/v1/config/export")
    assert export_a.status_code == 200, export_a.text
    assert export_b.status_code == 200, export_b.text
    assert "Support" in _role_names(export_a.json())
    assert "Support" not in _role_names(export_b.json())
    targets_a = [
        str(item["data"]["target"]) for item in export_a.json()["kinds"].get("customizations", [])
    ]
    targets_b = [
        str(item["data"]["target"]) for item in export_b.json()["kinds"].get("customizations", [])
    ]
    assert WIDGET in targets_a
    assert WIDGET not in targets_b


async def test_plan_and_apply_round_trip_across_tenants(seed: dict[str, Any]) -> None:
    """Exporting A and applying to B reproduces A's kinds in B."""
    transport_a = httpx.ASGITransport(app=_app_for(seed["tenant_a"]))
    transport_b = httpx.ASGITransport(app=_app_for(seed["tenant_b"]))
    async with (
        httpx.AsyncClient(transport=transport_a, base_url="http://test") as client_a,
        httpx.AsyncClient(transport=transport_b, base_url="http://test") as client_b,
    ):
        applied = await client_a.post("/api/v1/config/apply", json=_config_doc())
        assert applied.status_code == 200, applied.text
        export_a = (await client_a.get("/api/v1/config/export")).json()
        plan = await client_b.post("/api/v1/config/plan", json=export_a)
        assert plan.status_code == 200, plan.text
        body = plan.json()
        assert body["has_changes"] is True
        assert body["errors"] == []
        assert {action["action"] for action in body["actions"]} <= {"create", "noop", "delete"}
        assert any(action["action"] == "create" for action in body["actions"])
        apply = await client_b.post("/api/v1/config/apply", json=export_a)
        assert apply.status_code == 200, apply.text
        assert apply.json()["ok"] is True
        export_b = (await client_b.get("/api/v1/config/export")).json()

    def _snapshot(document: dict[str, Any]) -> dict[str, list[Any]]:
        return {
            kind: sorted((item["identifier"], item["fingerprint"]) for item in items)
            for kind, items in document["kinds"].items()
        }

    assert _snapshot(export_b) == _snapshot(export_a)

    # Re-applying is a no-op.
    transport_b2 = httpx.ASGITransport(app=_app_for(seed["tenant_b"]))
    async with httpx.AsyncClient(transport=transport_b2, base_url="http://test") as client_b:
        again = await client_b.post("/api/v1/config/plan", json=export_a)
        assert again.status_code == 200, again.text
        assert again.json()["has_changes"] is False


async def test_an_edit_in_the_app_keeps_what_the_file_says(seed: dict[str, Any]) -> None:
    """File, edit in the app, export, apply: only the edit is a change (#482)."""
    document = _config_doc()
    payload = {
        "name": "x_note",
        "type": "select",
        "label": "Note",
        "description": "Why?",
        "options": {"choices": ["Yes", "No"], "max_length": 9},
        "read_only": True,
        "in_filter": True,
        "personal_data": True,
        "ignore_user_permissions": True,
        "depends_on": "eval:doc.widget_name",
        "of_the_future": 1,
    }
    document["kinds"]["customizations"][0]["payload"] = payload
    transport = httpx.ASGITransport(app=_app_for(seed["tenant_a"]))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:

        async def edit(**patch: Any) -> dict[str, Any]:
            field = f"/api/v1/meta/{WIDGET}/custom-fields/x_note"
            edited = await client.patch(field, json=patch)
            assert edited.status_code == 200, edited.text
            export = (await client.get("/api/v1/config/export")).json()
            plan = await client.post("/api/v1/config/plan", json=export)
            assert plan.json()["has_changes"] is False, plan.text
            [item] = export["kinds"]["customizations"]
            stored: dict[str, Any] = item["data"]["payload"]
            return stored

        applied = await client.post("/api/v1/config/apply", json=document)
        assert applied.json()["ok"] is True, applied.text
        assert await edit(label="Remark", required=True) == {
            **payload,
            "label": "Remark",
            "required": True,
        }
        meta = (await client.get(f"/api/v1/meta/{WIDGET}")).json()
        [field] = [item for item in meta["fields"] if item["name"] == "x_note"]
        assert (field["personal_data"], field["label"]) == (True, "Remark")

        # The file takes the edit back; an edit that changes nothing changes nothing.
        assert (await client.post("/api/v1/config/apply", json=document)).json()["ok"] is True
        assert await edit(label="Note", required=False, personal_data=True) == payload


async def test_non_admin_is_forbidden(seed: dict[str, Any]) -> None:
    """Employees get 403 on export, plan and apply alike."""
    transport = httpx.ASGITransport(app=_app_for(seed["tenant_plain"], roles=("Employee",)))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        assert (await client.get("/api/v1/config/export")).status_code == 403
        assert (await client.post("/api/v1/config/plan", json=_config_doc())).status_code == 403
        assert (await client.post("/api/v1/config/apply", json=_config_doc())).status_code == 403


async def test_schema_and_shape_rejections(seed: dict[str, Any]) -> None:
    """Unknown versions, unknown kinds and non-JSON bodies are 400."""
    transport = httpx.ASGITransport(app=_app_for(seed["tenant_a"]))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        bad_version = await client.post(
            "/api/v1/config/plan", json={"format_version": 999, "kinds": {}}
        )
        assert bad_version.status_code == 400, bad_version.text
        bad_kind = await client.post(
            "/api/v1/config/plan",
            json={"format_version": 1, "kinds": {"time_machine": []}},
        )
        assert bad_kind.status_code == 400, bad_kind.text
        not_json = await client.post(
            "/api/v1/config/plan",
            content=b"not json at all",
            headers={"Content-Type": "application/json"},
        )
        assert not_json.status_code == 400, not_json.text
        too_big = await client.post(
            "/api/v1/config/plan",
            json={"format_version": 1, "kinds": {}, "pad": "x" * 2_100_000},
        )
        assert too_big.status_code == 400, too_big.text


async def test_unresolvable_secret_fails_apply(
    seed: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A webhook whose env reference is missing fails the plan and the apply."""
    monkeypatch.setenv("JUSTERP_WEBHOOK_SECRET_KEY", Fernet.generate_key().decode())
    monkeypatch.delenv(SECRET_VAR, raising=False)
    document = _config_doc()
    document["kinds"]["webhooks"] = [
        {
            "name": "WH-API",
            "title": "API hook",
            "target_url": "https://hooks.example.com/api",
            "event_types": ["core.Company.created"],
            "active": True,
            "secret_ref": f"env:{SECRET_VAR}",
        }
    ]
    transport = httpx.ASGITransport(app=_app_for(seed["tenant_a"]))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        plan = await client.post("/api/v1/config/plan", json=document)
        assert plan.status_code == 200, plan.text
        assert plan.json()["errors"], "missing secret must fail the plan"
        apply = await client.post("/api/v1/config/apply", json=document)
        assert apply.status_code == 400, apply.text

    # With the variable set, the same document applies and keeps no secret.
    monkeypatch.setenv(SECRET_VAR, "api-target-secret")
    transport = httpx.ASGITransport(app=_app_for(seed["tenant_b"]))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        apply = await client.post("/api/v1/config/apply", json=document)
        assert apply.status_code == 200, apply.text
        assert apply.json()["ok"] is True
        export = (await client.get("/api/v1/config/export")).json()
    payload_text = str(export)
    assert "api-target-secret" not in payload_text
    webhook = next(item for item in export["kinds"]["webhooks"] if item["data"]["name"] == "WH-API")
    assert webhook["data"]["secret_ref"] == f"env:{SECRET_VAR}"
