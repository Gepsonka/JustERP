"""List prints (issue #91, slice 1).

The current list view — filters, sort and visible columns — prints as a
table through the built-in list format and the same worker job path.
Bounded by ``MAX_LIST_ROWS`` with a clear error beyond it; rows and
columns are permission-filtered, so fields above the caller's level
never appear.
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
from erp_api.module_routers import clear_module_enabled_cache
from erp_core.db import close_pool, engine_transaction_for_job, get_pool
from erp_core.deps import RequestContext, get_request_context
from erp_core.events import WorkerEvent
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.modules.features import invalidate_feature_cache
from erp_printing.jobs import render_batch
from erp_worker.runner import HandlerContext
from fastapi import FastAPI

ADMIN_DSN = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
)

pytestmark = pytest.mark.db

CUSTOMER = "crm.Customer"
LISTS = "/api/v1/m/printing/lists/render"


async def _make_member(admin: asyncpg.Connection, tag: str) -> dict[str, Any]:
    tenant_id = uuid.uuid4()
    users: dict[str, UUID] = {}
    for label, _role in (("admin", "Tenant Admin"), ("manager", "Sales Manager")):
        user_id = uuid.uuid4()
        await admin.execute(
            "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
            user_id,
            f"plist-{tag}-{label}-{user_id.hex}@test.example",
        )
        users[label] = user_id
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Print List {tag}",
        f"plist-{tag}-{tenant_id.hex[:12]}",
    )
    for user_id in users.values():
        await admin.execute(
            'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
        )
    for _label, role in (("admin", "Tenant Admin"), ("manager", "Sales Manager")):
        await admin.execute(
            "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, $3)",
            uuid.uuid4(),
            tenant_id,
            role,
        )
        role_id = await admin.fetchval(
            "SELECT id FROM core.role WHERE tenant_id = $1 AND name = $2", tenant_id, role
        )
        holder = users["admin" if role == "Tenant Admin" else "manager"]
        await admin.execute(
            "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
            tenant_id,
            holder,
            role_id,
        )
    for module in ("core", "crm", "printing"):
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state) VALUES ($1, $2, 'enabled')",
            tenant_id,
            module,
        )
    return {"tenant_id": tenant_id, "users": users}


@pytest_asyncio.fixture
async def tenant() -> AsyncIterator[dict[str, Any]]:
    admin = await asyncpg.connect(ADMIN_DSN)
    created = await _make_member(admin, "a")
    try:
        yield created
    finally:
        try:
            tenant_id = created["tenant_id"]
            await admin.execute("DELETE FROM printing.print_batch WHERE tenant_id = $1", tenant_id)
            await admin.execute("DELETE FROM printing.print_log WHERE tenant_id = $1", tenant_id)
            await admin.execute(
                "DELETE FROM printing.print_format_version WHERE tenant_id = $1", tenant_id
            )
            await admin.execute("DELETE FROM printing.print_job WHERE tenant_id = $1", tenant_id)
            await admin.execute("DELETE FROM printing.print_format WHERE tenant_id = $1", tenant_id)
            await admin.execute("DELETE FROM crm.customer WHERE tenant_id = $1", tenant_id)
            await admin.execute("DELETE FROM core.naming_counter WHERE tenant_id = $1", tenant_id)
            await admin.execute("DELETE FROM events.outbox WHERE tenant_id = $1", tenant_id)
            await admin.execute(
                "DELETE FROM events.handler_deliveries WHERE tenant_id = $1", tenant_id
            )
            await admin.execute("DELETE FROM meta.tenant_module WHERE tenant_id = $1", tenant_id)
            await admin.execute("DELETE FROM core.user_role WHERE tenant_id = $1", tenant_id)
            await admin.execute("DELETE FROM core.role WHERE tenant_id = $1", tenant_id)
            await admin.execute("DELETE FROM audit.change_log WHERE tenant_id = $1", tenant_id)
            for user_id in created["users"].values():
                await admin.execute('DELETE FROM core."user" WHERE id = $1', user_id)
            await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
            for user_id in created["users"].values():
                await admin.execute("DELETE FROM auth.users WHERE id = $1", user_id)
        finally:
            clear_module_enabled_cache()
            invalidate_all_cached()
            invalidate_feature_cache()
            await admin.close()


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
    yield
    await close_pool()


def _app_for(tenant: dict[str, Any], label: str, roles: tuple[str, ...]) -> FastAPI:
    app = create_app()

    def _override() -> RequestContext:
        return RequestContext(
            user_id=str(tenant["users"][label]),
            tenant_id=str(tenant["tenant_id"]),
            roles=roles,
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


async def _run_batch(tenant_id: UUID, batch_id: str) -> dict[str, Any]:
    pool = await get_pool()
    async with engine_transaction_for_job(tenant_id=tenant_id, pool=pool) as tx:
        ctx = HandlerContext(tenant_id=tenant_id, event_id=uuid.uuid4(), connection=tx.connection)
        event = WorkerEvent(
            event_id=uuid.uuid4(),
            tenant_id=tenant_id,
            event_type="printing.batch_requested",
            entity_key="printing.PrintBatch",
            document_id=UUID(batch_id),
            payload={"batch_id": batch_id},
        )
        return await render_batch(event, ctx)  # type: ignore[return-value]


async def test_list_print_filters_columns_and_renders(
    tenant: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PRINTING_PDF_BACKEND", "test-double")
    admin_app = _app_for(tenant, "admin", ("Tenant Admin",))
    for name in ("Acme", "Beta", "Gamma"):
        created = await _request(
            admin_app, "POST", "/api/v1/resource/crm.Customer", json={"customer_name": name}
        )
        assert created.status_code == 201, created.text
    queued = await _request(
        admin_app,
        "POST",
        LISTS,
        json={"entity": CUSTOMER, "columns": ["name", "customer_name"], "limit": 100},
    )
    assert queued.status_code == 202, queued.text
    body = queued.json()
    assert body["mode"] == "list"
    assert body["total"] == 3
    outcome = await _run_batch(tenant["tenant_id"], body["batch_id"])
    assert outcome["pdf_size"] > 0
    status = (
        await _request(admin_app, "GET", f"/api/v1/m/printing/batches/{body['batch_id']}")
    ).json()
    assert status["status"] == "done"
    assert status["download_url"] is not None
    # The stored bytes are a real PDF mentioning the rows.
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        key = await admin.fetchval(
            "SELECT result_key FROM printing.print_batch WHERE id = $1", UUID(body["batch_id"])
        )
    finally:
        await admin.close()
    from erp_core.storage import get_s3_client, s3_settings_from_env

    settings = s3_settings_from_env()
    stored = get_s3_client(settings).get_object(Bucket=settings.bucket, Key=key)["Body"].read()
    assert stored.startswith(b"%PDF")
    assert b"Acme" in stored
    get_s3_client(settings).delete_object(Bucket=settings.bucket, Key=key)


async def test_list_print_rejects_beyond_max(tenant: dict[str, Any]) -> None:
    admin_app = _app_for(tenant, "admin", ("Tenant Admin",))
    refused = await _request(admin_app, "POST", LISTS, json={"entity": CUSTOMER, "limit": 501})
    assert refused.status_code == 400, refused.text
    assert "500" in refused.text
    assert "narrow" in refused.text


async def test_list_print_hides_restricted_fields(tenant: dict[str, Any]) -> None:
    admin_app = _app_for(tenant, "admin", ("Tenant Admin",))
    seed = await _request(
        admin_app,
        "POST",
        "/api/v1/resource/crm.Customer",
        json={"customer_name": "Hidden Field Co", "phone": "555-HIDDEN"},
    )
    assert seed.status_code == 201, seed.text
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await admin.execute(
            "UPDATE meta.field SET permlevel = 1"
            " WHERE entity_key = 'crm.Customer' AND fieldname = 'phone'"
        )
        await admin.execute(
            "INSERT INTO meta.permission"
            " (entity_key, role, permlevel, module, can_read, can_print)"
            " VALUES ('crm.Customer', 'Tenant Admin', 1, 'crm-list-test', TRUE, TRUE)"
            " ON CONFLICT DO NOTHING"
        )
        invalidate_all_cached()
        manager_app = _app_for(tenant, "manager", ("Sales Manager",))
        queued = await _request(
            manager_app,
            "POST",
            LISTS,
            json={"entity": CUSTOMER, "columns": ["customer_name", "phone"], "limit": 100},
        )
        assert queued.status_code == 202, queued.text
        admin_db = await asyncpg.connect(ADMIN_DSN)
        try:
            row = await admin_db.fetchrow(
                "SELECT document_snapshots FROM printing.print_batch WHERE id = $1",
                UUID(queued.json()["batch_id"]),
            )
            import json as _json

            snapshots = _json.loads(row["document_snapshots"])
            assert snapshots, "expected pinned rows"
            for snapshot in snapshots:
                assert "phone" not in snapshot or not snapshot["phone"], snapshot
        finally:
            await admin_db.close()
    finally:
        await admin.execute(
            "UPDATE meta.field SET permlevel = 0"
            " WHERE entity_key = 'crm.Customer' AND fieldname = 'phone'"
        )
        await admin.execute("DELETE FROM meta.permission WHERE module = 'crm-list-test'")
        invalidate_all_cached()
        await admin.close()
