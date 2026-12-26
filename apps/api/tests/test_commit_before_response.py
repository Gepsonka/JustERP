"""The response starts only after the request transaction committed (issue #409).

``httpx.ASGITransport`` returns once the whole ASGI call has finished, so it
cannot tell a commit before the response from one after it. These tests run
the app under a real uvicorn server (:mod:`live_server`) and make the
``COMMIT`` itself slow or failing with a deferred constraint trigger on the
scratch table, which Postgres runs at commit time.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

import asyncpg
import httpx
import pytest
import pytest_asyncio
from erp_api.settings import ApiSettings
from erp_core.db import close_pool, get_pool
from erp_core.deps import RequestContext, TransactionContext
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.testing import create_identity_user, delete_identity_user
from fastapi import APIRouter
from live_server import live_server
from scratch import disable_modules, drop_widget, enable_modules, ensure_widget

pytestmark = pytest.mark.db

DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")

WIDGETS = "/api/v1/resource/t99.Widget"

#: How long the slow commit takes.
COMMIT_SECONDS = 0.5

#: Text of the simulated commit failure; it must never reach a client.
FAILURE_TEXT = "t409 internal failure text"

# The row's ``notes`` choose what the COMMIT does: ``slow``, or an SQLSTATE
# to fail with.
_COMMIT_TRIGGER = f"""
CREATE OR REPLACE FUNCTION t99.at_commit() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.notes = 'slow' THEN
    PERFORM pg_sleep({COMMIT_SECONDS});
  ELSIF NEW.notes IS NOT NULL THEN
    RAISE EXCEPTION '{FAILURE_TEXT}' USING ERRCODE = NEW.notes;
  END IF;
  RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER at_commit AFTER INSERT ON t99.widget
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION t99.at_commit();
"""


@pytest_asyncio.fixture
async def admin() -> AsyncIterator[asyncpg.Connection]:
    connection = await asyncpg.connect(DSN)
    try:
        yield connection
    finally:
        await connection.close()


@pytest_asyncio.fixture
async def ctx(admin: asyncpg.Connection) -> AsyncIterator[RequestContext]:
    """A Tenant Admin of a fresh tenant, with the scratch entity and its commit trigger."""
    tenant_id, user_id, role_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    await drop_widget(admin)
    try:
        await ensure_widget(admin)
        await admin.execute(_COMMIT_TRIGGER)
        await create_identity_user(admin, user_id, f"t409-{user_id.hex}@test.example")
        await admin.execute(
            "INSERT INTO core.tenant (id, name, slug) VALUES ($1, 'Commit', $2)",
            tenant_id,
            f"t409-{tenant_id.hex[:12]}",
        )
        await admin.execute(
            'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
        )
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
        await enable_modules(admin, tenant_id)
        yield RequestContext(
            user_id=str(user_id), tenant_id=str(tenant_id), roles=("Tenant Admin",)
        )
    finally:
        await close_pool()
        await disable_modules(admin, tenant_id)
        await drop_widget(admin)
        await admin.execute("DROP FUNCTION IF EXISTS t99.at_commit()")
        for table in (
            "core.idempotency_key",
            "core.naming_counter",
            "events.outbox",
            "core.user_role",
            "core.role",
            "audit.change_log",
        ):
            await admin.execute(f"DELETE FROM {table} WHERE tenant_id = $1", tenant_id)  # noqa: S608 fixed table names from a literal tuple
        await admin.execute('DELETE FROM core."user" WHERE id = $1', user_id)
        await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
        await delete_identity_user(admin, user_id)
        invalidate_all_cached()


@pytest_asyncio.fixture
async def client(ctx: RequestContext) -> AsyncIterator[httpx.AsyncClient]:
    async with live_server(ctx) as base_url, httpx.AsyncClient(base_url=base_url) as http:
        yield http


async def _stored(admin: asyncpg.Connection, ctx: RequestContext) -> dict[str, int]:
    """Rows of the tenant one save writes: the document and its event."""
    tenant_id = UUID(ctx.tenant_id)
    return {
        table: await admin.fetchval(
            f"SELECT count(*) FROM {table} WHERE tenant_id = $1 AND {where}",  # noqa: S608 literals below
            tenant_id,
        )
        for table, where in (
            ("t99.widget", "TRUE"),
            ("events.outbox", "entity_key = 't99.Widget'"),
        )
    }


NOTHING = {"t99.widget": 0, "events.outbox": 0}
ONE_SAVE = {"t99.widget": 1, "events.outbox": 1}


async def test_failed_commit_answers_500_without_details(
    client: httpx.AsyncClient, admin: asyncpg.Connection, ctx: RequestContext
) -> None:
    response = await client.post(WIDGETS, json={"widget_name": "Lost", "notes": "23514"})
    assert response.status_code == 500, response.text
    assert response.headers["content-type"] == "application/problem+json"
    body = response.json()
    assert set(body) == {"type", "title", "status"}
    assert body["type"] == "internal_error"
    assert FAILURE_TEXT not in response.text
    assert await _stored(admin, ctx) == NOTHING


@pytest.mark.parametrize("sqlstate", ["40P01", "40001"])
async def test_commit_that_loses_a_race_answers_a_retryable_409(
    client: httpx.AsyncClient, admin: asyncpg.Connection, ctx: RequestContext, sqlstate: str
) -> None:
    response = await client.post(WIDGETS, json={"widget_name": "Raced", "notes": sqlstate})
    assert response.status_code == 409, response.text
    assert response.json()["details"] == {"retryable": True}
    assert FAILURE_TEXT not in response.text
    assert await _stored(admin, ctx) == NOTHING


async def test_read_right_after_a_write_sees_it(
    client: httpx.AsyncClient, admin: asyncpg.Connection, ctx: RequestContext
) -> None:
    created = await client.post(WIDGETS, json={"widget_name": "Fresh", "notes": "slow"})
    assert created.status_code == 201, created.text
    assert await _stored(admin, ctx) == ONE_SAVE
    read = await client.get(f"{WIDGETS}/{created.json()['id']}")
    assert read.status_code == 200, read.text


async def test_the_connection_is_free_once_the_response_arrives(client: httpx.AsyncClient) -> None:
    created = await client.post(WIDGETS, json={"widget_name": "Freed", "notes": "slow"})
    assert await _all_connections_idle()
    assert created.status_code == 201, created.text


async def test_idempotent_retry_after_a_failed_commit_saves_once(
    client: httpx.AsyncClient, admin: asyncpg.Connection, ctx: RequestContext
) -> None:
    async def _save() -> httpx.Response:
        return await client.post(
            WIDGETS,
            json={"widget_name": "Retried", "notes": "23514"},
            headers={"Idempotency-Key": "t409-retry"},
        )

    failed = await _save()
    assert failed.status_code == 500, failed.text
    # The key went with the write: no success is stored for a rolled-back save.
    assert not await admin.fetchval(
        "SELECT count(*) FROM core.idempotency_key WHERE tenant_id = $1", UUID(ctx.tenant_id)
    )

    await admin.execute("ALTER TABLE t99.widget DISABLE TRIGGER at_commit")
    retried = await _save()
    assert retried.status_code == 201, retried.text
    assert "idempotent-replay" not in retried.headers
    replayed = await _save()
    assert replayed.status_code == 201, replayed.text
    assert replayed.headers["idempotent-replay"] == "true"
    assert replayed.json() == retried.json()
    assert await _stored(admin, ctx) == ONE_SAVE


async def _all_connections_idle() -> bool:
    pool = await get_pool()
    return bool(pool.get_idle_size() == pool.get_size())


async def _wait_until(condition: Callable[[], Awaitable[bool]]) -> None:
    async with asyncio.timeout(10):
        while not await condition():  # noqa: ASYNC110 state of Postgres and the pool, no event to wait for
            await asyncio.sleep(0.01)


swallowing = APIRouter()


@swallowing.post("/__t418_swallow")
async def _swallow(tx: TransactionContext) -> dict[str, bool]:
    """Save something, then catch a database error without a savepoint."""
    await tx.emit("t418.Swallowed", entity_key="t99.Widget")
    with contextlib.suppress(asyncpg.DivisionByZeroError):
        await tx.connection.fetchval("SELECT 1 / 0")
    return {"saved": True}


async def test_an_endpoint_that_swallows_a_database_error_fails(
    admin: asyncpg.Connection, ctx: RequestContext
) -> None:
    async with (
        live_server(ctx, router=swallowing) as base_url,
        httpx.AsyncClient(base_url=base_url) as client,
    ):
        response = await client.post("/__t418_swallow")
    assert response.status_code == 500, response.text
    assert set(response.json()) == {"type", "title", "status"}
    assert await _stored(admin, ctx) == NOTHING


async def _post_and_hang_up(
    base_url: str, payload: dict[str, Any], hang_up_when: Callable[[], Awaitable[bool]]
) -> None:
    """Send one create and close the socket, without reading, once the condition holds."""
    address = urlsplit(base_url)
    _, writer = await asyncio.open_connection(address.hostname, address.port)
    body = json.dumps(payload).encode()
    writer.write(
        f"POST {WIDGETS} HTTP/1.1\r\nHost: test\r\nContent-Type: application/json\r\n"
        f"Content-Length: {len(body)}\r\n\r\n".encode()
        + body
    )
    await writer.drain()
    await _wait_until(hang_up_when)
    writer.close()
    await writer.wait_closed()


@pytest.mark.parametrize("flood_guard", [False, True])
async def test_client_gone_during_the_commit_leaves_a_complete_save(
    admin: asyncpg.Connection, ctx: RequestContext, *, flood_guard: bool
) -> None:
    # The flood guard is a Starlette BaseHTTPMiddleware, which runs the
    # request in a task group of its own.
    settings = ApiSettings(rate_limit_ip_max_requests=1000 if flood_guard else 0)

    async def _committing() -> bool:
        return bool(
            await admin.fetchval(
                "SELECT count(*) FROM pg_stat_activity"
                " WHERE datname = current_database() AND query = 'COMMIT;' AND state = 'active'"
            )
        )

    async with live_server(ctx, settings) as base_url:
        await _post_and_hang_up(base_url, {"widget_name": "Gone", "notes": "slow"}, _committing)
        assert await _stored(admin, ctx) == NOTHING
        await _wait_until(_all_connections_idle)
    assert await _stored(admin, ctx) == ONE_SAVE
