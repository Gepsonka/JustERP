"""PrintJob field visibility on the generic API (issue #274).

The identifying and diagnostic job fields (``document_id``, the versions,
``error``) sit at permlevel 1, granted to Tenant Admin only: the generic
read API has no per-row owner rule, so member roles must never see another
user's job details there (the module's own ``GET /jobs/{id}`` keeps its
owner-or-admin rule). ``status`` stays level 0 so every role keeps its
list-view badge.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from typing import Any

import asyncpg
import httpx
import pytest
import pytest_asyncio
from erp_core.db import close_pool
from erp_core.deps import RequestContext, get_request_context
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.modules.features import invalidate_feature_cache
from erp_core.testing import (
    clear_module_enabled_cache,
    create_app,
    create_identity_user,
    delete_identity_user,
)
from fastapi import FastAPI

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")

pytestmark = pytest.mark.db

JOB = "printing.PrintJob"


async def _add_user(
    admin: asyncpg.Connection, tenant_id: Any, tag: str, role: str
) -> dict[str, Any]:
    user_id = uuid.uuid4()
    await create_identity_user(admin, user_id, f"prtvis-{tag}-{user_id.hex}@test.example")
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
    )
    role_id = await admin.fetchval(
        "SELECT id FROM core.role WHERE tenant_id = $1 AND name = $2", tenant_id, role
    )
    if role_id is None:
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
async def shop() -> AsyncIterator[dict[str, Any]]:
    """Tenant Admin plus two Sales Users, printing enabled, one failed job."""
    admin = await asyncpg.connect(ADMIN_DSN)
    tenant_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        "Print Vis",
        f"prtvis-{tenant_id.hex[:12]}",
    )
    users = {
        "tenant_id": tenant_id,
        "admin": await _add_user(admin, tenant_id, "adm", "Tenant Admin"),
        "requester": await _add_user(admin, tenant_id, "req", "Sales User"),
        "other": await _add_user(admin, tenant_id, "other", "Sales User"),
    }
    for module in ("core", "printing"):
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state) VALUES ($1, $2, 'enabled')",
            tenant_id,
            module,
        )
    format_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO printing.print_format (id, tenant_id, name, entity_key, title)"
        " VALUES ($1, $2, 'PF-1', 'crm.Customer', 'T')",
        format_id,
        tenant_id,
    )
    job_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO printing.print_job (id, tenant_id, name, format_id, entity_key,"
        " document_id, document_version, format_version, status, requested_by, error)"
        " VALUES ($1, $2, 'PRINTJOB-x', $3, 'crm.Customer', $4, 3, 1, 'failed', $5, $6)",
        job_id,
        tenant_id,
        format_id,
        uuid.uuid4(),
        users["requester"]["user_id"],
        "TemplateError: undefined variable 'customer.secret_note' at line 12",
    )
    invalidate_all_cached()
    clear_module_enabled_cache()
    try:
        yield {**users, "job_id": job_id}
    finally:
        try:
            await admin.execute("DELETE FROM printing.print_job WHERE tenant_id = $1", tenant_id)
            await admin.execute("DELETE FROM printing.print_format WHERE tenant_id = $1", tenant_id)
            await admin.execute("DELETE FROM core.naming_counter WHERE tenant_id = $1", tenant_id)
            await admin.execute("DELETE FROM events.outbox WHERE tenant_id = $1", tenant_id)
            await admin.execute(
                "DELETE FROM events.handler_deliveries WHERE tenant_id = $1", tenant_id
            )
            await admin.execute("DELETE FROM meta.tenant_module WHERE tenant_id = $1", tenant_id)
            await admin.execute("DELETE FROM core.user_role WHERE tenant_id = $1", tenant_id)
            await admin.execute("DELETE FROM core.role WHERE tenant_id = $1", tenant_id)
            await admin.execute("DELETE FROM audit.change_log WHERE tenant_id = $1", tenant_id)
            for key in ("admin", "requester", "other"):
                await admin.execute('DELETE FROM core."user" WHERE id = $1', users[key]["user_id"])
                await delete_identity_user(admin, users[key]["user_id"])
            await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
        finally:
            clear_module_enabled_cache()
            invalidate_all_cached()
            invalidate_feature_cache()
            await admin.close()


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
    yield
    await close_pool()


def _app_for(member: dict[str, Any], role: str) -> FastAPI:
    app = create_app()

    def _override() -> RequestContext:
        return RequestContext(
            user_id=str(member["user_id"]),
            tenant_id=str(member["tenant_id"]),
            roles=(role,),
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


async def test_other_member_sees_status_but_not_job_details(shop: dict[str, Any]) -> None:
    other = _app_for(shop["other"], "Sales User")
    listed = await _request(other, "GET", f"/api/v1/resource/{JOB}")
    assert listed.status_code == 200, listed.text
    assert len(listed.json()["items"]) == 1, listed.text
    row = listed.json()["items"][0]
    assert row["status"] == "failed", row
    for hidden in ("document_id", "document_version", "format_version", "error"):
        assert hidden not in row, (hidden, row)
    assert "secret_note" not in listed.text

    got = await _request(other, "GET", f"/api/v1/resource/{JOB}/{shop['job_id']}")
    assert got.status_code == 200, got.text
    assert got.json()["status"] == "failed", got.text
    for hidden in ("document_id", "document_version", "format_version", "error"):
        assert hidden not in got.json(), (hidden, got.text)


async def test_admin_still_sees_job_details(shop: dict[str, Any]) -> None:
    admin_app = _app_for(shop["admin"], "Tenant Admin")
    got = await _request(admin_app, "GET", f"/api/v1/resource/{JOB}/{shop['job_id']}")
    assert got.status_code == 200, got.text
    assert got.json()["status"] == "failed", got.text
    assert got.json()["document_version"] == 3, got.text
    assert "secret_note" in str(got.json()["error"]), got.text


async def test_no_role_sees_or_filters_internal_columns(shop: dict[str, Any]) -> None:
    """The snapshot and the file key are columns of the row, not fields of the entity."""
    admin_app = _app_for(shop["admin"], "Tenant Admin")
    got = await _request(admin_app, "GET", f"/api/v1/resource/{JOB}/{shop['job_id']}")
    listed = await _request(admin_app, "GET", f"/api/v1/resource/{JOB}")
    for name in ("format_id", "document_snapshot", "requested_by", "pdf_key", "pdf_size"):
        assert name not in got.json(), (name, got.text)
        assert name not in listed.json()["items"][0], (name, listed.text)
    filtered = await _request(
        admin_app,
        "GET",
        f"/api/v1/resource/{JOB}",
        params={"filters": '{"field": "pdf_key", "op": "like", "value": "%a%"}'},
    )
    assert filtered.status_code == 400, filtered.text


async def test_member_cannot_filter_or_select_hidden_job_fields(shop: dict[str, Any]) -> None:
    other = _app_for(shop["other"], "Sales User")
    filtered = await _request(
        other,
        "GET",
        f"/api/v1/resource/{JOB}",
        params={"filters": '{"field": "error", "op": "like", "value": "%secret%"}'},
    )
    assert filtered.status_code == 400, filtered.text

    selected = await _request(
        other, "GET", f"/api/v1/resource/{JOB}", params={"fields": "status,error"}
    )
    assert selected.status_code == 200, selected.text
    row = selected.json()["items"][0]
    assert row["status"] == "failed" and "error" not in row, row
