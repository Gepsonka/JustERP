"""Expired answers of repeatable requests go, for every tenant (issue #550)."""

from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import AsyncIterator
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from erp_core.data import Component, acting_as
from erp_core.db import CheckedConnection
from erp_core.kernel.stored_answers import delete_expired_answers
from erp_worker import stored_answers
from erp_worker.stored_answers import delete_expired, run_forever_cleanup

DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")

pytestmark = pytest.mark.db


@pytest_asyncio.fixture
async def connection() -> AsyncIterator[asyncpg.Connection]:
    made = await asyncpg.connect(DSN, connection_class=CheckedConnection)
    yield made
    await made.close()


@pytest_asyncio.fixture
async def tenants(connection: asyncpg.Connection) -> AsyncIterator[list[UUID]]:
    """An active and a suspended tenant, with three expired keys and a valid one each."""
    made = []
    for status in ("active", "suspended"):
        tenant_id = uuid.uuid4()
        made.append(tenant_id)
        await connection.execute(
            "INSERT INTO core.tenant (id, name, slug, status) VALUES ($1, 'Answers', $2, $3)",
            tenant_id,
            f"answers-{tenant_id.hex[:12]}",
            status,
        )
        for key, age in (("old-1", 9), ("old-2", 8), ("old-3", 8), ("valid", 6)):
            await connection.execute(
                "INSERT INTO core.idempotency_key (tenant_id, user_id, key, fingerprint,"
                " status_code, response_body, records, expires_at) VALUES ($1, $1, $2, 'f',"
                " 201, '{}', '{}', now() + make_interval(days => 7 - $3::int))",
                tenant_id,
                key,
                age,
            )
    yield made
    await connection.execute("DELETE FROM core.tenant WHERE id = ANY($1::uuid[])", made)


async def keys(connection: asyncpg.Connection, tenant_id: UUID) -> list[str]:
    rows = await connection.fetch(
        "SELECT key FROM core.idempotency_key WHERE tenant_id = $1 ORDER BY key", tenant_id
    )
    return [str(row["key"]) for row in rows]


async def test_expired_keys_go_in_portions_also_of_a_suspended_tenant(
    connection: asyncpg.Connection, tenants: list[UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    portions = []
    real = delete_expired_answers

    async def counted(current: asyncpg.Connection, *, limit: int) -> int:
        portions.append(await real(current, limit=limit))
        return portions[-1]

    monkeypatch.setattr(stored_answers, "delete_expired_answers", counted)
    with acting_as(Component.WORKER):
        assert await delete_expired(connection, stop_event=asyncio.Event(), portion=2) >= 6
    assert max(portions) == 2
    assert [await keys(connection, tenant) for tenant in tenants] == [["valid"], ["valid"]]


async def test_a_key_in_use_is_passed_over(
    connection: asyncpg.Connection, tenants: list[UUID]
) -> None:
    user = await asyncpg.connect(DSN)
    try:
        async with user.transaction():
            await user.execute(
                "SELECT 1 FROM core.idempotency_key WHERE tenant_id = $1 AND key = 'old-1'"
                " FOR UPDATE",
                tenants[0],
            )
            async with asyncio.timeout(10):
                await delete_expired(connection, stop_event=asyncio.Event())
    finally:
        await user.close()
    assert await keys(connection, tenants[0]) == ["old-1", "valid"]


async def test_a_worker_that_stops_begins_no_other_portion(
    connection: asyncpg.Connection, tenants: list[UUID]
) -> None:
    stop = asyncio.Event()
    stop.set()
    assert await delete_expired(connection, stop_event=stop) == 0
    assert len(await keys(connection, tenants[0])) == 4


async def test_the_loop_goes_on_after_a_failure(
    connection: asyncpg.Connection, tenants: list[UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    rounds = 0
    real = stored_answers.delete_expired

    async def fails_once(current: asyncpg.Connection, *, stop_event: asyncio.Event) -> int:
        nonlocal rounds
        rounds += 1
        if rounds == 1:
            raise ConnectionError("the database restarts")
        deleted = await real(current, stop_event=stop_event)
        stop_event.set()
        return deleted

    monkeypatch.setattr(stored_answers, "delete_expired", fails_once)
    async with asyncio.timeout(20):
        await run_forever_cleanup(stop_event=asyncio.Event(), interval_seconds=0.01)
    assert rounds == 2
    assert await keys(connection, tenants[1]) == ["valid"]
