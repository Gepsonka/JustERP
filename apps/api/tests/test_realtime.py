"""Tests for the realtime SSE stream (``ARCHITECTURE.md`` §17.3).

DB tests (``pytest.mark.db``) run against the test database with per-test
tenants: permission refusal, unknown entities, a hint reaching a
subscriber after a real commit through the real dispatch path, tenant
isolation, disconnect cleanup, token-expiry close, and the
concurrent-stream caps. Streams run over a live uvicorn server (see
:mod:`live_server`): ``httpx.ASGITransport`` buffers the whole body, so it
can never read an SSE stream. Pure hub tests (tenant/entity fan-out,
malformed payloads) need no database and run everywhere.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import asyncpg
import httpx
import pytest
import pytest_asyncio
from erp_api.realtime import hub
from erp_api.settings import ApiSettings
from erp_core.db import close_pool
from erp_core.deps import RequestContext
from erp_core.metadata.compiler import invalidate_all_cached
from live_server import dispatch_until_drained, live_server, next_data_payload, next_line
from scratch import disable_modules, drop_widget, enable_modules, ensure_widget

ADMIN_DSN = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
)
WORKER_DSN = os.environ.get(
    "WORKER_DATABASE_URL",
    "postgresql://erp_worker:postgres@127.0.0.1:54322/postgres",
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


@pytest.mark.db
async def test_hub_listening_tracks_attach_stop_and_restart() -> None:
    await hub.reset_for_tests()
    try:
        await hub.start()
        await hub.wait_until_listening(timeout=10.0)
        assert hub._listening.is_set()
        await hub.stop()
        assert not hub._listening.is_set()
        # A waiter started while detached blocks until the new LISTEN
        # lands — it must not resolve on the stale pre-stop signal.
        waiter = asyncio.create_task(hub.wait_until_listening(timeout=10.0))
        await asyncio.sleep(0.2)
        assert not waiter.done()
        await hub.start()
        await asyncio.wait_for(waiter, timeout=10.0)
        assert hub._listening.is_set()
    finally:
        await hub.stop()
        await hub.start()
        await hub.wait_until_listening(timeout=10.0)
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


async def test_hub_stream_caps_are_per_user_and_per_tenant() -> None:
    await hub.reset_for_tests()
    try:
        assert (
            await hub.try_acquire_slot(
                principal_key="t:u1", tenant_key="t", per_user=1, per_tenant=10
            )
            is None
        )
        # The tripped limit is reported: per-user first.
        assert (
            await hub.try_acquire_slot(
                principal_key="t:u1", tenant_key="t", per_user=1, per_tenant=10
            )
            == 1
        )
        assert (
            await hub.try_acquire_slot(
                principal_key="t:u2", tenant_key="t", per_user=1, per_tenant=10
            )
            is None
        )
        assert (
            await hub.try_acquire_slot(
                principal_key="t2:u3", tenant_key="t2", per_user=1, per_tenant=1
            )
            is None
        )
        assert (
            await hub.try_acquire_slot(
                principal_key="t2:u4", tenant_key="t2", per_user=10, per_tenant=1
            )
            == 1
        )
        await hub.release_slot(principal_key="t:u1", tenant_key="t")
        assert (
            await hub.try_acquire_slot(
                principal_key="t:u1", tenant_key="t", per_user=1, per_tenant=10
            )
            is None
        )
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


async def _add_user_to_role(
    admin: asyncpg.Connection, tenant_id: UUID, tag: str, role: str
) -> dict[str, UUID]:
    """Add a user to an existing role (``core.role`` is unique per tenant+name)."""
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
        "SELECT id FROM core.role WHERE tenant_id = $1 AND name = $2", tenant_id, role
    )
    assert role_id is not None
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
    # Clean slate first: a failed setup skips teardown (it runs only after
    # yield), so partial tables/catalog rows from an aborted run are
    # dropped here rather than leaking into the next test.
    await drop_widget(admin)
    await ensure_widget(admin)
    tenant = await _make_member(admin, "shop", ["Tenant Admin"])
    tenant_id: UUID = tenant["tenant_id"]
    # A grant-less role in the same tenant: membership passes, the read
    # gate refuses (mirrors test_permissions.py). A second Tenant Admin
    # exercises the per-tenant stream cap.
    visitor = await _add_user(admin, tenant_id, "visitor", "Visitor")
    second = await _add_user_to_role(admin, tenant_id, "second", "Tenant Admin")
    await enable_modules(admin, tenant_id)
    await hub.reset_for_tests()
    try:
        yield {"tenant_id": tenant_id, "admin": tenant, "visitor": visitor, "second": second}
    finally:
        try:
            # The lifecycle trigger blocks hard deletes of submitted and
            # cancelled rows, so teardown bypasses triggers (superuser
            # connection, tenant-scoped deletes only).
            await admin.execute("SET session_replication_role = 'replica'")
            try:
                for target in ("t99.widget", "core.naming_counter", "events.outbox"):
                    await admin.execute(f"DELETE FROM {target} WHERE tenant_id = $1", tenant_id)  # noqa: S608 fixed table names from a literal tuple
            finally:
                await admin.execute("RESET session_replication_role")
            for table in ("core.user_role", "core.role", "audit.change_log"):
                await admin.execute(f"DELETE FROM {table} WHERE tenant_id = $1", tenant_id)  # noqa: S608 fixed table names from a literal tuple
            for uid in (tenant["user_id"], visitor["user_id"], second["user_id"]):
                await admin.execute('DELETE FROM core."user" WHERE id = $1', uid)
            await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
            for uid in (tenant["user_id"], visitor["user_id"], second["user_id"]):
                await admin.execute("DELETE FROM auth.users WHERE id = $1", uid)
            await disable_modules(admin, tenant_id)
        finally:
            await hub.reset_for_tests()
            await drop_widget(admin)
            invalidate_all_cached()
            await admin.close()


@pytest_asyncio.fixture
async def worker() -> AsyncIterator[asyncpg.Connection]:
    connection = await asyncpg.connect(WORKER_DSN)
    try:
        yield connection
    finally:
        await connection.close()


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
    yield
    await close_pool()


def _ctx_for(
    tenant_id: UUID,
    user_id: UUID,
    roles: tuple[str, ...],
    exp: float | None = None,
) -> RequestContext:
    return RequestContext(
        user_id=str(user_id),
        tenant_id=str(tenant_id),
        roles=roles,
        platform_admin=False,
        principal_type="user",
        scopes=(),
        exp=exp,
    )


WORKFLOW: dict[str, Any] = {
    "workflow": "Widget Review",
    "entity": WIDGET,
    "states": [
        {"name": "Draft", "docstatus": 0, "edit_roles": ["Tenant Admin"]},
        {"name": "Review", "docstatus": 0, "edit_roles": ["Tenant Admin"]},
    ],
    "transitions": [
        {
            "name": "Send for Review",
            "from": "Draft",
            "to": "Review",
            "roles": ["Tenant Admin"],
        },
    ],
}


async def _install_workflow(admin: asyncpg.Connection) -> None:
    await admin.execute(
        "INSERT INTO meta.workflow (entity_key, module, name, definition)"
        " VALUES ($1, 't99', $2, $3::jsonb)"
        " ON CONFLICT (entity_key) DO UPDATE SET module = 't99', name = $2,"
        "  definition = $3::jsonb, is_active = true, updated_at = now()",
        WIDGET,
        WORKFLOW["workflow"],
        json.dumps(WORKFLOW),
    )
    invalidate_all_cached()


async def _drop_workflow(admin: asyncpg.Connection) -> None:
    await admin.execute("DELETE FROM meta.workflow WHERE entity_key = $1", WIDGET)
    invalidate_all_cached()


@pytest.mark.db
async def test_stream_refuses_without_read_permission(members: dict[str, Any]) -> None:
    ctx = _ctx_for(members["tenant_id"], members["visitor"]["user_id"], ("Visitor",))
    async with live_server(ctx) as base_url, httpx.AsyncClient(base_url=base_url) as client:
        response = await client.get(f"/api/v1/realtime/stream?entity={WIDGET}")
    assert response.status_code == 403
    body = response.json()
    assert body["type"] == "forbidden"
    assert WIDGET in body.get("detail", "")


@pytest.mark.db
async def test_stream_unknown_entity_is_404(members: dict[str, Any]) -> None:
    ctx = _ctx_for(members["tenant_id"], members["admin"]["user_id"], ("Tenant Admin",))
    async with live_server(ctx) as base_url, httpx.AsyncClient(base_url=base_url) as client:
        response = await client.get("/api/v1/realtime/stream?entity=nope.Bad")
    assert response.status_code == 404


@pytest.mark.db
async def test_stream_hint_reaches_subscriber_after_commit(
    members: dict[str, Any], worker: asyncpg.Connection
) -> None:
    tenant_id: UUID = members["tenant_id"]
    admin = members["admin"]
    ctx = _ctx_for(tenant_id, admin["user_id"], ("Tenant Admin",))
    async with live_server(ctx) as base_url, httpx.AsyncClient(base_url=base_url) as client:
        created = await client.post(
            f"/api/v1/resource/{WIDGET}", json={"widget_name": "Live Widget"}
        )
        assert created.status_code == 201, created.text
        document = created.json()
    stream_url = f"/api/v1/realtime/stream?entity={WIDGET}"
    async with (
        live_server(ctx) as base_url,
        httpx.AsyncClient(base_url=base_url) as client,
        client.stream("GET", stream_url) as stream,
    ):
        assert stream.status_code == 200
        assert stream.headers["content-type"].startswith("text/event-stream")
        lines = stream.aiter_lines()
        assert await next_line(lines) == ": connected"
        # The real path: move the committed outbox row; its
        # pg_notify travels over the replica's LISTEN connection.
        # (The commit lands just after the 200, so drain with a deadline
        # instead of dispatching once and racing it.)
        dispatched = await dispatch_until_drained(worker, tenant_id)
        assert len(dispatched) == 1
        hint = await next_data_payload(lines)
    assert hint == {
        "entity": WIDGET,
        "id": document["id"],
        "version": document["version"],
        "event": "created",
    }


@pytest.mark.db
async def test_stream_hint_versions_match_record_versions(
    members: dict[str, Any], worker: asyncpg.Connection
) -> None:
    tenant_id: UUID = members["tenant_id"]
    admin = members["admin"]
    ctx = _ctx_for(tenant_id, admin["user_id"], ("Tenant Admin",))
    setup = await asyncpg.connect(ADMIN_DSN)
    try:
        await _install_workflow(setup)
    finally:
        await setup.close()
    try:
        stream_url = f"/api/v1/realtime/stream?entity={WIDGET}"
        async with (
            live_server(ctx) as base_url,
            httpx.AsyncClient(base_url=base_url) as client,
            client.stream("GET", stream_url) as stream,
        ):
            assert stream.status_code == 200
            lines = stream.aiter_lines()
            assert await next_line(lines) == ": connected"
            created = await client.post(
                f"/api/v1/resource/{WIDGET}", json={"widget_name": "Versioned"}
            )
            assert created.status_code == 201, created.text
            assert created.json()["version"] == 1
            moved = await dispatch_until_drained(worker, tenant_id, min_rows=1)
            assert len(moved) == 1
            assert await next_data_payload(lines) == {
                "entity": WIDGET,
                "id": created.json()["id"],
                "version": 1,
                "event": "created",
            }
            patched = await client.patch(
                f"/api/v1/resource/{WIDGET}/{created.json()['id']}",
                json={"phone": "+31-20-1234567", "version": 1},
            )
            assert patched.status_code == 200, patched.text
            assert patched.json()["version"] == 2
            moved = await dispatch_until_drained(worker, tenant_id, min_rows=1)
            assert len(moved) == 1
            assert await next_data_payload(lines) == {
                "entity": WIDGET,
                "id": created.json()["id"],
                "version": 2,
                "event": "updated",
            }
            # A transition that leaves docstatus alone emits workflow
            # rows only: the stream still notifies exactly once, as an
            # `updated` hint at the post-transition version.
            transitioned = await client.post(
                f"/api/v1/resource/{WIDGET}/{created.json()['id']}/actions/Send for Review",
                json={"version": 2},
            )
            assert transitioned.status_code == 200, transitioned.text
            assert transitioned.json()["version"] == 3
            assert transitioned.json()["workflow_state"] == "Review"
            moved_rows = await dispatch_until_drained(worker, tenant_id, min_rows=2)
            assert len(moved_rows) == 2
            assert await next_data_payload(lines) == {
                "entity": WIDGET,
                "id": created.json()["id"],
                "version": 3,
                "event": "updated",
            }
            with pytest.raises(TimeoutError):
                await next_data_payload(lines, timeout=1.0)
    finally:
        teardown = await asyncpg.connect(ADMIN_DSN)
        try:
            await _drop_workflow(teardown)
        finally:
            await teardown.close()


@pytest.mark.db
async def test_stream_hint_versions_after_submit_cancel_and_delete(
    members: dict[str, Any], worker: asyncpg.Connection
) -> None:
    tenant_id: UUID = members["tenant_id"]
    admin = members["admin"]
    ctx = _ctx_for(tenant_id, admin["user_id"], ("Tenant Admin",))
    setup = await asyncpg.connect(ADMIN_DSN)
    try:
        await setup.execute("UPDATE meta.entity SET is_submittable = TRUE WHERE key = $1", WIDGET)
        invalidate_all_cached()
    finally:
        await setup.close()
    try:
        stream_url = f"/api/v1/realtime/stream?entity={WIDGET}"
        async with (
            live_server(ctx) as base_url,
            httpx.AsyncClient(base_url=base_url) as client,
            client.stream("GET", stream_url) as stream,
        ):
            assert stream.status_code == 200
            lines = stream.aiter_lines()
            assert await next_line(lines) == ": connected"

            async def _dispatch_and_read() -> dict[str, Any]:
                await dispatch_until_drained(worker, tenant_id)
                return await next_data_payload(lines)

            created = await client.post(
                f"/api/v1/resource/{WIDGET}", json={"widget_name": "Lifecycle"}
            )
            assert created.status_code == 201, created.text
            doc_id = created.json()["id"]
            assert await _dispatch_and_read() == {
                "entity": WIDGET,
                "id": doc_id,
                "version": 1,
                "event": "created",
            }
            submitted = await client.post(
                f"/api/v1/resource/{WIDGET}/{doc_id}/actions/submit", json={"version": 1}
            )
            assert submitted.status_code == 200, submitted.text
            assert await _dispatch_and_read() == {
                "entity": WIDGET,
                "id": doc_id,
                "version": 2,
                "event": "submitted",
            }
            cancelled = await client.post(
                f"/api/v1/resource/{WIDGET}/{doc_id}/actions/cancel", json={"version": 2}
            )
            assert cancelled.status_code == 200, cancelled.text
            assert await _dispatch_and_read() == {
                "entity": WIDGET,
                "id": doc_id,
                "version": 3,
                "event": "cancelled",
            }
            # A draft deletes outright: the hint names the pre-delete version.
            draft = await client.post(f"/api/v1/resource/{WIDGET}", json={"widget_name": "Scrap"})
            assert draft.status_code == 201, draft.text
            draft_id = draft.json()["id"]
            assert await _dispatch_and_read() == {
                "entity": WIDGET,
                "id": draft_id,
                "version": 1,
                "event": "created",
            }
            deleted = await client.request(
                "DELETE",
                f"/api/v1/resource/{WIDGET}/{draft_id}",
                json={"version": 1},
            )
            assert deleted.status_code == 204, deleted.text
            assert await _dispatch_and_read() == {
                "entity": WIDGET,
                "id": draft_id,
                "version": 1,
                "event": "deleted",
            }
    finally:
        teardown = await asyncpg.connect(ADMIN_DSN)
        try:
            await teardown.execute(
                "UPDATE meta.entity SET is_submittable = FALSE WHERE key = $1", WIDGET
            )
            invalidate_all_cached()
        finally:
            await teardown.close()


@pytest.mark.db
async def test_stream_never_sends_other_tenant_hints(
    members: dict[str, Any], worker: asyncpg.Connection
) -> None:
    tenant_id: UUID = members["tenant_id"]
    admin = members["admin"]
    ctx = _ctx_for(tenant_id, admin["user_id"], ("Tenant Admin",))
    foreign_id = uuid.uuid4()
    foreign_doc = uuid.uuid4()
    setup = await asyncpg.connect(ADMIN_DSN)
    try:
        await setup.execute(
            "INSERT INTO events.outbox (tenant_id, event_type, entity_key, document_id, payload)"
            " VALUES ($1, $2, $3, $4, $5::jsonb)",
            foreign_id,
            "t99.Widget.created",
            "t99.Widget",
            foreign_doc,
            json.dumps({"version": 7}),
        )
    finally:
        await setup.close()
    try:
        async with (
            live_server(ctx) as base_url,
            httpx.AsyncClient(base_url=base_url) as client,
            client.stream("GET", f"/api/v1/realtime/stream?entity={WIDGET}") as stream,
        ):
            assert stream.status_code == 200
            lines = stream.aiter_lines()
            assert await next_line(lines) == ": connected"
            # A real foreign-tenant NOTIFY over the replica's LISTEN
            # connection must never reach this tenant's stream. Sleep
            # instead of a timed read: cancelling httpx's pending
            # next-line poll would break the stream, while anything queued
            # here surfaces as the next payload and fails the id assert.
            moved = await dispatch_until_drained(worker, foreign_id, min_rows=1)
            assert len(moved) == 1
            await asyncio.sleep(1.0)
            # ...while the tenant's own hints still arrive afterwards.
            own_id = uuid.uuid4()
            hub.publish_local(
                {
                    "tenant_id": str(tenant_id),
                    "entity": WIDGET,
                    "id": str(own_id),
                    "version": 1,
                    "event": "created",
                }
            )
            assert (await next_data_payload(lines))["id"] == str(own_id)
    finally:
        cleanup = await asyncpg.connect(ADMIN_DSN)
        try:
            await cleanup.execute("DELETE FROM events.outbox WHERE tenant_id = $1", foreign_id)
        finally:
            await cleanup.close()


@pytest.mark.db
async def test_stream_disconnect_cleans_up(members: dict[str, Any]) -> None:
    tenant_id: UUID = members["tenant_id"]
    admin = members["admin"]
    ctx = _ctx_for(tenant_id, admin["user_id"], ("Tenant Admin",))
    async with (
        live_server(ctx) as base_url,
        httpx.AsyncClient(base_url=base_url) as client,
        client.stream("GET", f"/api/v1/realtime/stream?entity={WIDGET}") as stream,
    ):
        assert stream.status_code == 200
        lines = stream.aiter_lines()
        assert await next_line(lines) == ": connected"
        await asyncio.sleep(0.2)
        assert len(hub._subscribers) == 1
    principal_key = f"{tenant_id}:user:{admin['user_id']}"
    for _ in range(100):
        if not hub._subscribers and not hub._user_streams and not hub._tenant_streams:
            break
        await asyncio.sleep(0.05)
    assert not hub._subscribers
    # The disconnect returned the per-user and per-tenant slots too.
    assert hub._user_streams.get(principal_key, 0) == 0
    assert hub._tenant_streams.get(str(tenant_id), 0) == 0


@pytest.mark.db
async def test_stream_closes_when_token_expires(members: dict[str, Any]) -> None:
    tenant_id: UUID = members["tenant_id"]
    admin = members["admin"]
    # The verified token's expiry ends the stream (auth itself is stubbed,
    # so the expiry travels on the context, as it would on a real token).
    ctx = _ctx_for(tenant_id, admin["user_id"], ("Tenant Admin",), exp=time.time() + 2)
    stream_url = f"/api/v1/realtime/stream?entity={WIDGET}"
    async with (
        live_server(ctx) as base_url,
        httpx.AsyncClient(base_url=base_url) as client,
        client.stream("GET", stream_url) as stream,
    ):
        assert stream.status_code == 200
        lines = stream.aiter_lines()
        assert await next_line(lines) == ": connected"
        # The blank line terminating the SSE comment, then EOF: the
        # server ends the stream at exp, so reading past the end
        # raises instead of hanging.
        assert await next_line(lines) == ""
        with pytest.raises(StopAsyncIteration):
            await asyncio.wait_for(lines.__anext__(), timeout=10.0)


@pytest.mark.db
async def test_stream_caps_connections_per_user(members: dict[str, Any]) -> None:
    tenant_id: UUID = members["tenant_id"]
    admin = members["admin"]
    ctx = _ctx_for(tenant_id, admin["user_id"], ("Tenant Admin",))
    settings = ApiSettings(rate_limit_streams_per_user=1, rate_limit_streams_per_tenant=100)
    stream_url = f"/api/v1/realtime/stream?entity={WIDGET}"
    async with (
        live_server(ctx, settings) as base_url,
        httpx.AsyncClient(base_url=base_url) as client,
        client.stream("GET", stream_url) as first,
    ):
        assert first.status_code == 200
        refused = await client.get(stream_url)
        assert refused.status_code == 429
        assert refused.json()["type"] == "rate_limited"
        assert "retry-after" in refused.headers
    # The closed stream returned its slot: subscribing works again.
    async with (
        live_server(ctx, settings) as base_url,
        httpx.AsyncClient(base_url=base_url) as client,
        client.stream("GET", stream_url) as reopened,
    ):
        assert reopened.status_code == 200
        assert await next_line(reopened.aiter_lines()) == ": connected"


@pytest.mark.db
async def test_stream_caps_connections_per_tenant(members: dict[str, Any]) -> None:
    tenant_id: UUID = members["tenant_id"]
    admin = members["admin"]
    ctx_a = _ctx_for(tenant_id, admin["user_id"], ("Tenant Admin",))
    ctx_b = _ctx_for(tenant_id, members["second"]["user_id"], ("Tenant Admin",))
    settings = ApiSettings(rate_limit_streams_per_user=10, rate_limit_streams_per_tenant=1)
    stream_url = f"/api/v1/realtime/stream?entity={WIDGET}"
    async with (
        live_server(ctx_a, settings) as base_a,
        live_server(ctx_b, settings) as base_b,
        httpx.AsyncClient(base_url=base_a) as client_a,
        httpx.AsyncClient(base_url=base_b) as client_b,
        client_a.stream("GET", stream_url) as first,
    ):
        assert first.status_code == 200
        refused = await client_b.get(stream_url)
        assert refused.status_code == 429
        assert refused.json()["type"] == "rate_limited"
