"""Ledger API guard tests (issue #46, ``ARCHITECTURE.md`` §20).

Ledger entities are append-only: the generic resource writes (create,
update, delete, submit, cancel, amend) refuse them with a 400 that names
the posting path, while reads stay open and tenant-scoped. The scratch
``t99.Flow`` entity stands in for future business ledgers. Runs against
the branch database with per-test tenants; everything seeded is deleted
afterwards.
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
from fastapi import FastAPI

ADMIN_DSN = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
)

pytestmark = pytest.mark.db

FLOW = "t99.Flow"

_DEFINITION = json.dumps(
    {
        "entity": "Flow",
        "module": "t99",
        "table": "t99.flow",
        "label": "Flow",
        "ledger": {
            "dimensions": ["region", "category"],
            "amounts": ["qty", "amount"],
            "allow_negative": False,
        },
        "fields": [
            {"name": "region", "type": "data"},
            {"name": "category", "type": "data"},
            {"name": "qty", "type": "quantity"},
            {"name": "amount", "type": "decimal"},
        ],
    }
)


async def _ensure_flow(admin: asyncpg.Connection) -> None:
    """Scratch ``t99.Flow`` catalog rows and table (no business meaning)."""
    await admin.execute("CREATE SCHEMA IF NOT EXISTS t99")
    await admin.execute("SELECT core.create_entity_table('t99', 'flow', false)")
    await admin.execute(
        "ALTER TABLE t99.flow"
        " ADD COLUMN IF NOT EXISTS region text,"
        " ADD COLUMN IF NOT EXISTS category text,"
        " ADD COLUMN IF NOT EXISTS qty numeric,"
        " ADD COLUMN IF NOT EXISTS amount numeric"
    )
    await admin.execute("SELECT core.apply_ledger_standards('t99', 'flow')")
    await admin.execute(
        "INSERT INTO meta.entity"
        " (key, module, table_name, label, is_submittable, definition)"
        " VALUES ('t99.Flow', 't99', 't99.flow', 'Flow', FALSE, $1::jsonb)",
        _DEFINITION,
    )
    await admin.execute(
        "INSERT INTO meta.field"
        " (entity_key, fieldname, module, fieldtype, label, storage,"
        "  required, read_only, in_list_view, in_filter)"
        " VALUES"
        "  ('t99.Flow', 'region', 't99', 'data', 'Region', 'column',"
        "   TRUE, FALSE, TRUE, TRUE),"
        "  ('t99.Flow', 'category', 't99', 'data', 'Category', 'column',"
        "   TRUE, FALSE, TRUE, TRUE),"
        "  ('t99.Flow', 'qty', 't99', 'quantity', 'Qty', 'column',"
        "   TRUE, FALSE, FALSE, FALSE),"
        "  ('t99.Flow', 'amount', 't99', 'decimal', 'Amount', 'column',"
        "   TRUE, FALSE, FALSE, FALSE)"
    )
    await admin.execute(
        "INSERT INTO meta.permission"
        " (entity_key, role, permlevel, module,"
        "  can_read, can_write, can_create, can_delete, can_submit, can_cancel)"
        " VALUES"
        "  ('t99.Flow', 'Tenant Admin', 0, 't99',"
        "   TRUE, TRUE, TRUE, TRUE, TRUE, TRUE)"
    )


async def _drop_flow(admin: asyncpg.Connection) -> None:
    await admin.execute("DELETE FROM meta.permission WHERE entity_key = $1", FLOW)
    await admin.execute("DELETE FROM meta.field WHERE entity_key = $1", FLOW)
    await admin.execute("DELETE FROM meta.entity WHERE key = $1", FLOW)
    await admin.execute("DROP TABLE IF EXISTS t99.flow")


async def _make_member(admin: asyncpg.Connection, tag: str) -> dict[str, UUID]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
        user_id,
        f"led46api-{tag}-{user_id.hex}@test.example",
    )
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Ledger {tag}",
        f"led46-{tag}-{tenant_id.hex[:12]}",
    )
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
    )
    role_id = uuid.uuid4()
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
    yield
    await close_pool()


@pytest_asyncio.fixture
async def seed() -> AsyncIterator[dict[str, Any]]:
    admin = await asyncpg.connect(ADMIN_DSN)
    await _ensure_flow(admin)
    tenant_a = await _make_member(admin, "a")
    tenant_b = await _make_member(admin, "b")
    try:
        yield {"tenant_a": tenant_a, "tenant_b": tenant_b}
    finally:
        try:
            for tenant in (tenant_a, tenant_b):
                # No row deletes on t99.flow: the ledger trigger refuses
                # DELETE for every role, and DROP TABLE below removes rows.
                await admin.execute(
                    "DELETE FROM events.outbox WHERE tenant_id = $1", tenant["tenant_id"]
                )
                await admin.execute(
                    "DELETE FROM audit.change_log WHERE tenant_id = $1", tenant["tenant_id"]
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
            await _drop_flow(admin)
            invalidate_all_cached()
            await admin.close()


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


async def _seed_row(tenant_id: UUID) -> UUID:
    """Insert one ledger row straight into the table (bypasses the guard)."""
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        row_id: UUID = await admin.fetchval(
            "INSERT INTO t99.flow (tenant_id, name, region, category, qty, amount,"
            " source_entity, source_id)"
            " VALUES ($1, $2, 'north', 'a', 5, 50, 't99.Source', $3) RETURNING id",
            tenant_id,
            f"LED-{uuid.uuid4().hex[:8]}",
            uuid.uuid4(),
        )
        return UUID(str(row_id))
    finally:
        await admin.close()


async def test_create_on_ledger_is_refused(seed: dict[str, Any]) -> None:
    """POST names the posting path instead of inserting."""
    app = _app_for(seed["tenant_a"])
    response = await _request(app, "POST", f"/api/v1/resource/{FLOW}", json={"region": "north"})
    assert response.status_code == 400, response.text
    assert "append-only" in response.json()["title"].lower() or "append-only" in response.text


async def test_update_and_delete_on_ledger_are_refused(seed: dict[str, Any]) -> None:
    """PATCH and DELETE never reach the trigger: the guard answers first."""
    app = _app_for(seed["tenant_a"])
    row_id = await _seed_row(seed["tenant_a"]["tenant_id"])
    patched = await _request(
        app, "PATCH", f"/api/v1/resource/{FLOW}/{row_id}", json={"version": 1, "qty": 6}
    )
    assert patched.status_code == 400, patched.text
    assert "append-only" in patched.text
    deleted = await _request(
        app, "DELETE", f"/api/v1/resource/{FLOW}/{row_id}", json={"version": 1}
    )
    assert deleted.status_code == 400, deleted.text
    assert "append-only" in deleted.text


async def test_lifecycle_actions_on_ledger_are_refused(seed: dict[str, Any]) -> None:
    """Submit/cancel/amend have no meaning on entries: all three are 400."""
    app = _app_for(seed["tenant_a"])
    row_id = await _seed_row(seed["tenant_a"]["tenant_id"])
    for action in ("submit", "cancel", "amend"):
        response = await _request(
            app,
            "POST",
            f"/api/v1/resource/{FLOW}/{row_id}/actions/{action}",
            json={"version": 1},
        )
        assert response.status_code == 400, (action, response.text)
        assert "append-only" in response.text


async def test_reads_on_ledger_stay_open_and_tenant_scoped(seed: dict[str, Any]) -> None:
    """Auditors list and read entries; foreign rows read as 404."""
    own_id = await _seed_row(seed["tenant_a"]["tenant_id"])
    foreign_id = await _seed_row(seed["tenant_b"]["tenant_id"])
    app = _app_for(seed["tenant_a"])
    listed = await _request(app, "GET", f"/api/v1/resource/{FLOW}")
    assert listed.status_code == 200, listed.text
    assert [item["id"] for item in listed.json()["items"]] == [str(own_id)]
    read = await _request(app, "GET", f"/api/v1/resource/{FLOW}/{own_id}")
    assert read.status_code == 200, read.text
    missing = await _request(app, "GET", f"/api/v1/resource/{FLOW}/{foreign_id}")
    assert missing.status_code == 404, missing.text
