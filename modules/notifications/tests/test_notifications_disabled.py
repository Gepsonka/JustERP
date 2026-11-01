"""Disabled-module behaviour (issue #225, §9.11, §9.12).

A tenant that has not enabled the ``notifications`` module gets 404 on
its routes (identical to an unknown path) while comments and mentions
still work — the mention fan-out degrades to a typed skip and no
notification row is created.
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
from erp_api.module_routers import clear_module_enabled_cache
from erp_core.db import close_pool
from erp_core.deps import RequestContext, get_request_context
from erp_core.metadata.compiler import invalidate_all_cached
from fastapi import FastAPI

ADMIN_DSN = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
)
ENGINE_DSN = os.environ.get(
    "ENGINE_DATABASE_URL", "postgresql://erp_engine:postgres@127.0.0.1:54322/postgres"
)

pytestmark = pytest.mark.db

NOTE = "t225.Note"


async def _make_member(admin: asyncpg.Connection, tag: str) -> dict[str, UUID]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
        user_id,
        f"n225-{tag}-{user_id.hex}@test.example",
    )
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"N225 {tag}",
        f"n225-{tag}-{tenant_id.hex[:12]}",
    )
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
    )
    role_id = await admin.fetchval(
        "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, 'Tenant Admin') RETURNING id",
        uuid.uuid4(),
        tenant_id,
    )
    await admin.execute(
        "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
        tenant_id,
        user_id,
        role_id,
    )
    return {"tenant_id": tenant_id, "user_id": user_id}


async def _make_user(admin: asyncpg.Connection, tenant_id: UUID, tag: str) -> UUID:
    user_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
        user_id,
        f"n225-{tag}-{user_id.hex}@test.example",
    )
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
    )
    role_id = await admin.fetchval(
        "SELECT id FROM core.role WHERE tenant_id = $1 AND name = 'Tenant Admin'", tenant_id
    )
    assert role_id is not None
    await admin.execute(
        "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
        tenant_id,
        user_id,
        role_id,
    )
    return user_id


@pytest_asyncio.fixture
async def disabled_seed() -> AsyncIterator[dict[str, Any]]:
    admin = await asyncpg.connect(ADMIN_DSN)
    member = await _make_member(admin, "disabled")
    tenant_id = member["tenant_id"]
    other_id = await _make_user(admin, tenant_id, "other")
    # Scratch entity for the comment target (kernel entities would do,
    # but the scratch keeps this suite hermetic like the transfer suite).
    await admin.execute("CREATE SCHEMA IF NOT EXISTS t225")
    await admin.execute("DROP TABLE IF EXISTS t225.note")
    await admin.execute("SELECT core.create_entity_table('t225', 'note', false)")
    await admin.execute("ALTER TABLE t225.note ADD COLUMN title text")
    await admin.execute(
        "INSERT INTO meta.entity"
        " (key, module, table_name, label, is_submittable, naming_rule, definition)"
        " VALUES ($1, 't225', 't225.note', 'Note', FALSE, $2::jsonb, $3::jsonb)",
        NOTE,
        json.dumps({"series": "T225-N-.#####"}),
        json.dumps({"entity": "Note", "fields": [{"name": "title", "type": "data"}]}),
    )
    await admin.execute(
        "INSERT INTO meta.field (entity_key, fieldname, module, fieldtype, label, storage)"
        " VALUES ($1, 'title', 't225', 'data', 'Title', 'column')",
        NOTE,
    )
    await admin.execute(
        "INSERT INTO meta.permission"
        " (entity_key, role, permlevel, module,"
        "  can_read, can_write, can_create, can_delete, can_submit, can_cancel)"
        " VALUES ($1, 'Tenant Admin', 0, 't225', TRUE, TRUE, TRUE, TRUE, FALSE, FALSE)",
        NOTE,
    )
    # No `meta.tenant_module` row: the tenant has not enabled notifications.
    await admin.execute("DELETE FROM meta.tenant_module WHERE tenant_id = $1", tenant_id)
    clear_module_enabled_cache()
    try:
        yield {"member": member, "other_id": other_id, "admin": admin}
    finally:
        try:
            await admin.execute("SET session_replication_role = 'replica'")
            try:
                await admin.execute(
                    "DELETE FROM notifications.notification WHERE tenant_id = $1", tenant_id
                )
                await admin.execute("DELETE FROM t225.note WHERE tenant_id = $1", tenant_id)
                await admin.execute("DELETE FROM core.comment WHERE tenant_id = $1", tenant_id)
                await admin.execute(
                    "DELETE FROM core.naming_counter WHERE tenant_id = $1", tenant_id
                )
                await admin.execute("DELETE FROM events.outbox WHERE tenant_id = $1", tenant_id)
                await admin.execute(
                    "DELETE FROM meta.tenant_module WHERE tenant_id = $1", tenant_id
                )
                await admin.execute("DELETE FROM core.user_role WHERE tenant_id = $1", tenant_id)
                await admin.execute("DELETE FROM core.role WHERE tenant_id = $1", tenant_id)
                await admin.execute('DELETE FROM core."user" WHERE id = $1', member["user_id"])
                await admin.execute('DELETE FROM core."user" WHERE id = $1', other_id)
                await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
                await admin.execute("DELETE FROM auth.users WHERE id = $1", member["user_id"])
                await admin.execute("DELETE FROM auth.users WHERE id = $1", other_id)
                await admin.execute("DELETE FROM meta.permission WHERE entity_key = $1", NOTE)
                await admin.execute("DELETE FROM meta.field WHERE entity_key = $1", NOTE)
                await admin.execute("DELETE FROM meta.entity WHERE key = $1", NOTE)
            finally:
                await admin.execute("RESET session_replication_role")
        finally:
            await admin.close()
            clear_module_enabled_cache()
            invalidate_all_cached()


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
    yield
    await close_pool()


def _app_for(member: dict[str, UUID]) -> FastAPI:
    app = create_app()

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
    return app


async def _request(app: FastAPI, method: str, path: str, **kwargs: Any) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.request(method, path, **kwargs)


async def test_disabled_tenant_gets_404_on_notification_routes(
    disabled_seed: dict[str, Any],
) -> None:
    """Without enablement every notification path reads as unknown (404)."""
    app = _app_for(disabled_seed["member"])
    for method, path in [
        ("GET", "/api/v1/notifications"),
        ("GET", "/api/v1/notifications/unread-count"),
        ("GET", "/api/v1/notifications/email-preference"),
        ("POST", "/api/v1/notifications/read-all"),
        ("GET", "/api/v1/m/notifications"),
    ]:
        response = await _request(app, method, path)
        assert response.status_code == 404, f"{method} {path}: {response.text}"


async def test_mentions_still_work_without_the_module(disabled_seed: dict[str, Any]) -> None:
    """Comments with mentions succeed and create no notification row."""
    member = disabled_seed["member"]
    other_id: UUID = disabled_seed["other_id"]
    app = _app_for(member)
    doc = await _request(app, "POST", f"/api/v1/resource/{NOTE}", json={"title": "Hello"})
    assert doc.status_code == 201, doc.text
    document_id = doc.json()["id"]
    posted = await _request(
        app,
        "POST",
        f"/api/v1/resource/{NOTE}/{document_id}/comments",
        json={"body": "hey there", "mentions": [str(other_id)]},
    )
    assert posted.status_code == 201, posted.text
    assert posted.json()["mentions"] == [str(other_id)]
    engine = await asyncpg.connect(ENGINE_DSN)
    try:
        await engine.execute(
            "SELECT set_config('app.tenant_id', $1, false)", str(member["tenant_id"])
        )
        count = await engine.fetchval(
            "SELECT count(*) FROM notifications.notification WHERE tenant_id = $1",
            member["tenant_id"],
        )
    finally:
        await engine.close()
    assert count == 0
