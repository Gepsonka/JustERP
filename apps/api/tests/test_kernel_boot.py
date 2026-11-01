"""Kernel-only boot (``ARCHITECTURE.md`` §9.11, issue #218).

A deployment with no modules at all still serves the kernel: the Company
list renders and comments work on kernel entities. The tenant has no
``meta.tenant_module`` rows — the kernel needs no enablement.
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
from erp_core.db import close_pool
from erp_core.deps import RequestContext, get_request_context
from erp_core.metadata.compiler import invalidate_all_cached
from fastapi import FastAPI

ADMIN_DSN = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
)

pytestmark = pytest.mark.db

COMPANY = "core.Company"


async def _make_member(admin: asyncpg.Connection, tag: str) -> dict[str, UUID]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
        user_id,
        f"kernel218-{tag}-{user_id.hex}@test.example",
    )
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Kernel218 {tag}",
        f"k218-{tag}-{tenant_id.hex[:12]}",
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


@pytest_asyncio.fixture
async def kernel_tenant() -> AsyncIterator[dict[str, UUID]]:
    admin = await asyncpg.connect(ADMIN_DSN)
    member = await _make_member(admin, "boot")
    tenant_id = member["tenant_id"]
    # No module flags: the kernel needs none. Scrub legacy rows so the
    # test proves a kernel-only boot, not a leftover enablement.
    await admin.execute("DELETE FROM meta.tenant_module WHERE tenant_id = $1", tenant_id)
    try:
        yield member
    finally:
        try:
            await admin.execute(
                "DELETE FROM core.comment WHERE tenant_id = $1", tenant_id
            )
            await admin.execute(
                "DELETE FROM core.company WHERE tenant_id = $1", tenant_id
            )
            await admin.execute(
                "DELETE FROM meta.tenant_module WHERE tenant_id = $1", tenant_id
            )
            await admin.execute(
                "DELETE FROM core.user_role WHERE tenant_id = $1", tenant_id
            )
            await admin.execute("DELETE FROM core.role WHERE tenant_id = $1", tenant_id)
            await admin.execute('DELETE FROM core."user" WHERE id = $1', member["user_id"])
            await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
            await admin.execute("DELETE FROM auth.users WHERE id = $1", member["user_id"])
        finally:
            await admin.close()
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


async def test_kernel_only_boot_serves_company_and_comments(
    kernel_tenant: dict[str, UUID],
) -> None:
    """No modules enabled: Company list works and comments work on it."""
    app = _app_for(kernel_tenant)

    created = await _request(
        app, "POST", f"/api/v1/resource/{COMPANY}", json={"company_name": "Kernel Co"}
    )
    assert created.status_code == 201, created.text
    document_id = created.json()["id"]

    listed = await _request(app, "GET", f"/api/v1/resource/{COMPANY}")
    assert listed.status_code == 200, listed.text
    assert any(row["id"] == document_id for row in listed.json()["items"])

    comment = await _request(
        app,
        "POST",
        f"/api/v1/resource/{COMPANY}/{document_id}/comments",
        json={"body": "kernel boot proves comments"},
    )
    assert comment.status_code == 201, comment.text

    timeline = await _request(
        app, "GET", f"/api/v1/resource/{COMPANY}/{document_id}/comments"
    )
    assert timeline.status_code == 200, timeline.text
    assert any(
        item.get("body") == "kernel boot proves comments"
        for item in timeline.json()["items"]
    )

    navigation = await _request(app, "GET", "/api/v1/meta/navigation")
    assert navigation.status_code == 200, navigation.text
    body = navigation.json()
    assert any(entry["path"] == f"/app/{COMPANY}" for entry in body["navigation"])
    assert "core" not in body["enabled_modules"]
