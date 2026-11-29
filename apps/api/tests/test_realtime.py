"""Tests for the realtime SSE stream (``ARCHITECTURE.md`` §17.3).

DB tests (``pytest.mark.db``) run against the shared local database with
per-test tenants: permission refusal, unknown entities, a hint reaching a
subscriber after a real commit, and disconnect cleanup. Pure hub tests
(tenant/entity fan-out, malformed payloads) need no database and run
everywhere.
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
from erp_api.realtime import hub
from erp_core.db import close_pool
from erp_core.deps import RequestContext, get_request_context
from erp_core.metadata.compiler import invalidate_all_cached
from fastapi import FastAPI
from scratch import disable_modules, drop_widget, enable_modules, ensure_widget

ADMIN_DSN = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
)

WIDGET = "t99.Widget"


# ---------------------------------------------------------------------------
# Hub unit tests (no database)
# ---------------------------------------------------------------------------


async def test_hub_fans_out_only_to_matching_tenant_and_entity() -> None:
    await hub.reset_for_tests()
    try:
        queue_a, unsub_a = await hub.subscribe(tenant_id="tenant-a", entities=frozenset({WIDGET}))
        queue_b, unsub_b = await hub.subscribe(tenant_id="tenant-b", entities=frozenset({WIDGET}))
        queue_other, unsub_other = await hub.subscribe(
            tenant_id="tenant-a", entities=frozenset({"t99.Node"})
        )
        hub.publish_local(
            {
                "tenant_id": "tenant-a",
                "entity": WIDGET,
                "id": "doc-1",
                "version": 2,
                "event": "updated",
            }
        )
        received = await asyncio.wait_for(queue_a.get(), timeout=1.0)
        assert received == {"entity": WIDGET, "id": "doc-1", "version": 2, "event": "updated"}
        for queue in (queue_b, queue_other):
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(queue.get(), timeout=0.05)
        await unsub_a()
        await unsub_b()
        await unsub_other()
    finally:
        await hub.reset_for_tests()


async def test_hub_ignores_malformed_notifies() -> None:
    await hub.reset_for_tests()
    try:
        queue, unsubscribe = await hub.subscribe(tenant_id="tenant-a", entities=frozenset({WIDGET}))
        hub.publish_local({"tenant_id": "tenant-a"})
        hub.publish_local({"entity": WIDGET})
        hub._on_notify(object(), 0, "realtime_hints", "not json")
        hub._on_notify(object(), 0, "realtime_hints", json.dumps({"tenant_id": "t"}))
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(queue.get(), timeout=0.05)
        await unsubscribe()
    finally:
        await hub.reset_for_tests()


async def test_hub_unsubscribe_cleans_up() -> None:
    await hub.reset_for_tests()
    try:
        _, unsubscribe = await hub.subscribe(tenant_id="tenant-a", entities=frozenset({WIDGET}))
        assert len(hub._subscribers) == 1
        await unsubscribe()
        assert len(hub._subscribers) == 0
    finally:
        await hub.reset_for_tests()


# ---------------------------------------------------------------------------
# DB fixtures (same seeding shape as test_permissions.py)
# ---------------------------------------------------------------------------


async def _make_member(admin: asyncpg.Connection, tag: str, roles: list[str]) -> dict[str, Any]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    email = f"resrt-{tag}-{user_id.hex}@test.example"
    slug = f"rrealt-{tag}-{tenant_id.hex[:12]}"
    await admin.execute(
        "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
        user_id,
        email,
    )
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Realtime {tag}",
        slug,
    )
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
    )
    for role in roles:
        await admin.execute(
            "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, $3)",
            uuid.uuid4(),
            tenant_id,
            role,
        )
        role_id = await admin.fetchval(
            "SELECT id FROM core.role WHERE tenant_id = $1 AND name = $2", tenant_id, role
        )
        await admin.execute(
            "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
            tenant_id,
            user_id,
            role_id,
        )
    return {"tenant_id": tenant_id, "user_id": user_id, "roles": roles}


async def _add_user(
    admin: asyncpg.Connection, tenant_id: UUID, tag: str, role: str
) -> dict[str, UUID]:
    user_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
        user_id,
        f"resrt-{tag}-{user_id.hex}@test.example",
    )
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)',
        user_id,
        tenant_id,
    )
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
async def members() -> AsyncIterator[dict[str, Any]]:
    admin = await asyncpg.connect(ADMIN_DSN)
    await ensure_widget(admin)
    tenant = await _make_member(admin, "shop", ["Tenant Admin"])
    tenant_id: UUID = tenant["tenant_id"]
    # A grant-less role in the same tenant: membership passes, the read
    # gate refuses (mirrors test_permissions.py).
    visitor = await _add_user(admin, tenant_id, "visitor", "Visitor")
    await enable_modules(admin, tenant_id)
    await hub.reset_for_tests()
    try:
        yield {"tenant_id": tenant_id, "admin": tenant, "visitor": visitor}
    finally:
        try:
            for target in ("t99.widget", "core.naming_counter", "events.outbox"):
                await admin.execute(f"DELETE FROM {target} WHERE tenant_id = $1", tenant_id)
            for table in ("core.user_role", "core.role", "audit.change_log"):
                await admin.execute(f"DELETE FROM {table} WHERE tenant_id = $1", tenant_id)
            for uid in (tenant["user_id"], visitor["user_id"]):
                await admin.execute('DELETE FROM core."user" WHERE id = $1', uid)
            await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
            for uid in (tenant["user_id"], visitor["user_id"]):
                await admin.execute("DELETE FROM auth.users WHERE id = $1", uid)
            await disable_modules(admin, tenant_id)
        finally:
            await hub.reset_for_tests()
            await drop_widget(admin)
            invalidate_all_cached()
            await admin.close()


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
    yield
    await close_pool()


def _ctx_for(tenant_id: UUID, user_id: UUID, roles: tuple[str, ...]) -> RequestContext:
    return RequestContext(
        user_id=str(user_id),
        tenant_id=str(tenant_id),
        roles=roles,
        platform_admin=False,
        principal_type="user",
        scopes=(),
    )


def _app_for(tenant_id: UUID, user_id: UUID, roles: tuple[str, ...]) -> FastAPI:
    app = create_app()

    def _override() -> RequestContext:
        return _ctx_for(tenant_id, user_id, roles)

    app.dependency_overrides[get_request_context] = _override
    return app


async def _get(app: FastAPI, path: str) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.get(path)


async def _read_data_events(
    response: httpx.Response, *, count: int, timeout: float = 5.0
) -> list[dict[str, Any]]:
    """Collect ``count`` SSE ``data:`` payloads from an open stream."""
    found: list[dict[str, Any]] = []

    async def _collect() -> list[dict[str, Any]]:
        async for line in response.aiter_lines():
            if line.startswith("data:"):
                found.append(json.loads(line[len("data:") :].strip()))
                if len(found) >= count:
                    return found
        return found

    return await asyncio.wait_for(_collect(), timeout=timeout)


@pytest.mark.db
async def test_stream_refuses_without_read_permission(members: dict[str, Any]) -> None:
    app = _app_for(members["tenant_id"], members["visitor"]["user_id"], ("Visitor",))
    response = await _get(app, f"/api/v1/realtime/stream?entity={WIDGET}")
    assert response.status_code == 403
    body = response.json()
    assert body["type"] == "forbidden"
    assert WIDGET in body.get("detail", "")


@pytest.mark.db
async def test_stream_unknown_entity_is_404(members: dict[str, Any]) -> None:
    app = _app_for(members["tenant_id"], members["admin"]["user_id"], ("Tenant Admin",))
    response = await _get(app, "/api/v1/realtime/stream?entity=nope.Bad")
    assert response.status_code == 404


@pytest.mark.db
async def test_stream_hint_reaches_subscriber_after_commit(members: dict[str, Any]) -> None:
    tenant_id: UUID = members["tenant_id"]
    admin = members["admin"]
    app = _app_for(tenant_id, admin["user_id"], ("Tenant Admin",))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        created = await client.post(
            f"/api/v1/resource/{WIDGET}", json={"widget_name": "Live Widget"}
        )
        assert created.status_code == 201, created.text
        document = created.json()

    async with (
        httpx.AsyncClient(transport=transport, base_url="http://test") as stream_client,
        stream_client.stream("GET", f"/api/v1/realtime/stream?entity={WIDGET}") as stream,
    ):
        assert stream.status_code == 200
        assert stream.headers["content-type"] == "text/event-stream"
        # The dispatcher would notify after moving this committed row;
        # publish the same hint the worker would send.
        hub.publish_local(
            {
                "tenant_id": str(tenant_id),
                "entity": WIDGET,
                "id": document["id"],
                "version": document["version"],
                "event": "created",
            }
        )
        events = await _read_data_events(stream, count=1)
    assert events == [
        {
            "entity": WIDGET,
            "id": document["id"],
            "version": document["version"],
            "event": "created",
        }
    ]


@pytest.mark.db
async def test_stream_never_sends_other_tenant_hints(members: dict[str, Any]) -> None:
    tenant_id: UUID = members["tenant_id"]
    admin = members["admin"]
    app = _app_for(tenant_id, admin["user_id"], ("Tenant Admin",))
    transport = httpx.ASGITransport(app=app)
    async with (
        httpx.AsyncClient(transport=transport, base_url="http://test") as stream_client,
        stream_client.stream("GET", f"/api/v1/realtime/stream?entity={WIDGET}") as stream,
    ):
        assert stream.status_code == 200
        hub.publish_local(
            {
                "tenant_id": str(uuid.uuid4()),
                "entity": WIDGET,
                "id": str(uuid.uuid4()),
                "version": 1,
                "event": "created",
            }
        )
        with pytest.raises(TimeoutError):
            await _read_data_events(stream, count=1, timeout=0.3)


@pytest.mark.db
async def test_stream_disconnect_cleans_up(members: dict[str, Any]) -> None:
    tenant_id: UUID = members["tenant_id"]
    admin = members["admin"]
    app = _app_for(tenant_id, admin["user_id"], ("Tenant Admin",))
    transport = httpx.ASGITransport(app=app)
    async with (
        httpx.AsyncClient(transport=transport, base_url="http://test") as stream_client,
        stream_client.stream("GET", f"/api/v1/realtime/stream?entity={WIDGET}") as stream,
    ):
        assert stream.status_code == 200
        await asyncio.sleep(0.05)
        assert len(hub._subscribers) == 1
    await asyncio.sleep(0.05)
    assert len(hub._subscribers) == 0
