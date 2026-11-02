"""Empty-body semantics for 204/304 (issue #58 review).

`JSONResponse(status_code=204, content=None)` and its 304 twin render
the JSON body `"null"` (4 bytes) on statuses that must carry no body.
Under uvicorn/httptools that mismatch surfaces as ~100
`RuntimeError: Response content longer than Content-Length` tracebacks
per live-stack run (Starlette sets Content-Length for `"null"` while
the server must send nothing for 204/304). The API layer now returns
bare `Response` for all eleven such handlers, and this suite pins the
empty body through the real HTTP API.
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

#: Every 204 handler the fix touched: (label, POST path, POST body, id getter, DELETE path).
DELETES: tuple[tuple[str, str, dict[str, Any], str], ...] = (
    ("role", "/api/v1/access/roles", {"name": "CustomEmpty"}, "id"),
    ("role-profile", "/api/v1/access/role-profiles", {"name": "EmptyProfile"}, "id"),
    (
        "module-profile",
        "/api/v1/access/module-profiles",
        {"name": "EmptyModuleProfile", "blocked_modules": []},
        "id",
    ),
)

#: Every conditional-GET 304 handler the fix touched.
ETAG_PATHS: tuple[str, ...] = (
    "/api/v1/meta/features",
    "/api/v1/meta/navigation",
    "/api/v1/meta/strings",
    "/api/v1/openapi.json",
    "/api/v1/meta/frontend-modules",
)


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


async def test_deletes_answer_empty_204(seed: dict[str, Any]) -> None:
    """All six DELETE handlers answer 204 with no body (was `"null"`)."""
    app = _app_for(seed["member"])
    user_id = str(seed["member"]["user_id"])
    for label, post_path, body, id_key in DELETES:
        created = await _request(app, "POST", post_path, json=body)
        assert created.status_code == 201, f"{label}: {created.text}"
        resource_id = created.json()[id_key]
        if label.endswith("profile"):
            assigned = await _request(
                app, "POST", f"{post_path}/{resource_id}/members", json={"user_id": user_id}
            )
            assert assigned.status_code == 201, f"{label} assign: {assigned.text}"
            unassigned = await _request(
                app, "DELETE", f"{post_path}/{resource_id}/members/{user_id}"
            )
            assert unassigned.status_code == 204, f"{label} unassign: {unassigned.text}"
            assert unassigned.content == b"", unassigned.content
        if label == "module-profile":
            delete_path = f"/api/v1/access/module-profiles/{resource_id}"
        elif label == "role-profile":
            delete_path = f"/api/v1/access/role-profiles/{resource_id}"
        else:
            delete_path = f"/api/v1/access/roles/{resource_id}"
        deleted = await _request(app, "DELETE", delete_path)
        assert deleted.status_code == 204, f"{label}: {deleted.text}"
        assert deleted.content == b"", deleted.content
    # The user-permission restriction needs an entity scope, unlike the
    # bare profile/role rows above.
    restricted = await _request(
        app,
        "POST",
        "/api/v1/access/user-permissions",
        json={
            "user_id": user_id,
            "entity_key": "core.Company",
            "value": str(uuid.uuid4()),
            "apply_to_all": True,
        },
    )
    assert restricted.status_code == 201, restricted.text
    removed = await _request(
        app, "DELETE", f"/api/v1/access/user-permissions/{restricted.json()['id']}"
    )
    assert removed.status_code == 204, removed.text
    assert removed.content == b"", removed.content


async def test_etag_matches_answer_empty_304(seed: dict[str, Any]) -> None:
    """All five conditional GETs answer 304 with no body (was `"null"`)."""
    app = _app_for(seed["member"])
    for path in ETAG_PATHS:
        first = await _request(app, "GET", path)
        assert first.status_code == 200, f"{path}: {first.text}"
        etag = first.headers.get("etag")
        assert etag, f"{path} response carries an ETag"
        second = await _request(app, "GET", path, headers={"if-none-match": etag})
        assert second.status_code == 304, f"{path}: {second.text}"
        assert second.content == b"", f"{path}: {second.content!r}"
