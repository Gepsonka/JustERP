"""Empty-body semantics for 204/304 (issue #58 review item 3).

`JSONResponse(status_code=204, content=None)` and its 304 twin render
the JSON body `"null"` (4 bytes) on statuses that must carry no body.
Under uvicorn/httptools that mismatch surfaces as ~100
`RuntimeError: Response content longer than Content-Length` tracebacks
per live-stack run (Starlette sets Content-Length for `"null"` while
the server must send nothing for 204/304). The API layer now returns
bare `Response` for both, and this suite pins the empty body through
the real HTTP API.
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
from fastapi import FastAPI

ADMIN_DSN = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
)

pytestmark = pytest.mark.db


async def _make_member(admin: asyncpg.Connection, tag: str) -> dict[str, UUID]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
        user_id,
        f"sem-{tag}-{user_id.hex}@test.example",
    )
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Sem {tag}",
        f"sem-{tag}-{tenant_id.hex[:12]}",
    )
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
    )
    await admin.execute(
        "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, 'Tenant Admin')",
        uuid.uuid4(),
        tenant_id,
    )
    role_id = await admin.fetchval(
        "SELECT id FROM core.role WHERE tenant_id = $1 AND name = 'Tenant Admin'", tenant_id
    )
    await admin.execute(
        "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
        tenant_id,
        user_id,
        role_id,
    )
    return {"tenant_id": tenant_id, "user_id": user_id}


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


@pytest_asyncio.fixture
async def seed() -> AsyncIterator[dict[str, Any]]:
    admin = await asyncpg.connect(ADMIN_DSN)
    member = await _make_member(admin, "http")
    try:
        yield {"member": member}
    finally:
        try:
            await admin.execute(
                "DELETE FROM core.user_role WHERE tenant_id = $1", member["tenant_id"]
            )
            await admin.execute("DELETE FROM core.role WHERE tenant_id = $1", member["tenant_id"])
            await admin.execute('DELETE FROM core."user" WHERE id = $1', member["user_id"])
            await admin.execute("DELETE FROM core.tenant WHERE id = $1", member["tenant_id"])
            await admin.execute(
                "DELETE FROM audit.change_log WHERE tenant_id = $1", member["tenant_id"]
            )
            await admin.execute("DELETE FROM auth.users WHERE id = $1", member["user_id"])
        finally:
            await close_pool()
            await admin.close()


async def _request(app: FastAPI, method: str, path: str, **kwargs: Any) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.request(method, path, **kwargs)


async def test_delete_returns_empty_204(seed: dict[str, Any]) -> None:
    """DELETE role answers 204 with no body (was `"null"` before the fix)."""
    app = _app_for(seed["member"])
    created = await _request(app, "POST", "/api/v1/access/roles", json={"name": "CustomEmpty"})
    assert created.status_code == 201, created.text
    role_id = created.json()["id"]
    deleted = await _request(app, "DELETE", f"/api/v1/access/roles/{role_id}")
    assert deleted.status_code == 204, deleted.text
    assert deleted.content == b"", deleted.content


async def test_etag_match_returns_empty_304(seed: dict[str, Any]) -> None:
    """Conditional GET answers 304 with no body (was `"null"` before the fix)."""
    app = _app_for(seed["member"])
    first = await _request(app, "GET", "/api/v1/meta/features")
    assert first.status_code == 200, first.text
    etag = first.headers.get("etag")
    assert etag, "features response carries an ETag"
    second = await _request(app, "GET", "/api/v1/meta/features", headers={"if-none-match": etag})
    assert second.status_code == 304, second.text
    assert second.content == b"", second.content
