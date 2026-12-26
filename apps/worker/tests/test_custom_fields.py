"""The worker's part of deleting a custom field (issue #482).

The index goes right after the deletion, the values in portions: each its own
transaction, so a record that is in use holds up neither the others nor itself.
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from erp_core import errors
from erp_core.db import engine_transaction_for_job
from erp_core.jobs import get_jobs
from erp_core.kernel.catalog_hooks import mark_catalog_hooks_stale
from erp_core.metadata import custom_fields as service
from erp_core.metadata.indexes import ensure_custom_field_index
from erp_core.testing.schema import create_entity_table
from erp_worker import custom_fields as jobs
from erp_worker.runner import DetachedContext

DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")
ENTITY = "tcf.Item"

pytestmark = pytest.mark.db


@pytest_asyncio.fixture
async def admin() -> AsyncIterator[asyncpg.Connection]:
    connection = await asyncpg.connect(DSN)
    try:
        yield connection
    finally:
        await connection.close()


@pytest_asyncio.fixture
async def ctx(admin: asyncpg.Connection) -> AsyncIterator[DetachedContext]:
    """A tenant with a scratch entity, as a detached job sees it."""
    tenant_id = uuid.uuid4()
    await admin.execute("CREATE SCHEMA IF NOT EXISTS tcf")
    await admin.execute("DROP TABLE IF EXISTS tcf.item")
    await create_entity_table(admin, "tcf", "item")
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, 'Fields', $2)",
        tenant_id,
        f"tcf-{tenant_id.hex[:12]}",
    )
    await admin.execute(
        "INSERT INTO meta.entity (key, module, table_name, label)"
        " VALUES ($1, 'tcf', 'tcf.item', 'Item') ON CONFLICT (key) DO NOTHING",
        ENTITY,
    )
    mark_catalog_hooks_stale()  # so the new table is audited
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2, statement_cache_size=0)
    try:
        yield DetachedContext(tenant_id=tenant_id, event_id=None, engine_pool=pool)
    finally:
        await pool.close()
        await admin.execute("DELETE FROM core.managed_index WHERE tenant_id = $1", tenant_id)
        await admin.execute(
            "DELETE FROM queue.q_default WHERE message ->> 'tenant_id' = $1", str(tenant_id)
        )
        await admin.execute("DELETE FROM meta.entity WHERE key = $1", ENTITY)
        await admin.execute("DROP SCHEMA tcf CASCADE")
        mark_catalog_hooks_stale()
        await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
        await admin.execute("DELETE FROM audit.change_log WHERE tenant_id = $1", tenant_id)


async def _items(admin: asyncpg.Connection, tenant_id: UUID, count: int) -> list[UUID]:
    rows = await admin.fetch(
        "INSERT INTO tcf.item (tenant_id, name, custom)"
        ' SELECT $1, \'I-\' || n, \'{"grade": "a", "shade": "b"}\''
        " FROM generate_series(1, $2) AS n RETURNING id",
        tenant_id,
        count,
    )
    return sorted(row["id"] for row in rows)


async def _delete_field(ctx: DetachedContext) -> None:
    async with engine_transaction_for_job(tenant_id=ctx.tenant_id, pool=ctx.engine_pool) as tx:
        await service.field_deleted(
            tx.connection,
            tenant_id=ctx.tenant_id,
            entity_key=ENTITY,
            name="grade",
            fieldtype="data",
            actor=None,
        )


async def _start(ctx: DetachedContext, records: int, actor: UUID | None = None) -> int:
    async with engine_transaction_for_job(tenant_id=ctx.tenant_id, pool=ctx.engine_pool) as tx:
        left = await service.start_clearing(
            tx.connection,
            tenant_id=ctx.tenant_id,
            entity_key=ENTITY,
            name="grade",
            records=records,
            actor=actor,
        )
    return left.records


async def _next_job(admin: asyncpg.Connection, ctx: DetachedContext, handler: str) -> Any:
    """Take the oldest message for ``handler`` and return its arguments."""
    message = await admin.fetchval(
        "DELETE FROM queue.q_default WHERE msg_id = (SELECT min(msg_id) FROM queue.q_default"
        " WHERE message ->> 'tenant_id' = $1 AND message ->> 'handler' = $2) RETURNING message",
        str(ctx.tenant_id),
        handler,
    )
    return None if message is None else json.loads(message)["payload"]


async def _with_value(admin: asyncpg.Connection, tenant_id: UUID) -> int:
    return int(
        await admin.fetchval(
            "SELECT count(*) FROM tcf.item WHERE tenant_id = $1 AND custom ? 'grade'", tenant_id
        )
    )


def test_the_jobs_are_registered_without_a_transaction() -> None:
    for name in (service.CLEAR_VALUES_JOB, service.DROP_INDEX_JOB):
        spec, _ = get_jobs().get(name)
        assert not spec.transaction
        assert spec.queue == "default"


async def test_the_index_goes_with_the_field(
    admin: asyncpg.Connection, ctx: DetachedContext
) -> None:
    field = await admin.fetchval(
        "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
        ' VALUES ($1, $2, \'custom_field\', \'{"name": "grade", "type": "data",'
        ' "in_filter": true}\') RETURNING id',
        ctx.tenant_id,
        ENTITY,
    )
    name = await ensure_custom_field_index(admin, "tcf", "item", "grade", "data", ctx.tenant_id)
    await admin.execute("DELETE FROM meta.customization WHERE id = $1", field)
    await _delete_field(ctx)
    arguments = await _next_job(admin, ctx, service.DROP_INDEX_JOB)
    await jobs.drop_custom_field_index(ctx, **arguments)
    assert await admin.fetchval("SELECT to_regclass($1)", f"tcf.{name}") is None
    await jobs.drop_custom_field_index(ctx, **arguments)  # a second delivery finds nothing


async def test_the_values_go_in_portions(
    admin: asyncpg.Connection, ctx: DetachedContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service, "PORTION", 2)
    monkeypatch.setattr(jobs, "PORTIONS_PER_RUN", 2)
    await _items(admin, ctx.tenant_id, 9)
    actor = uuid.uuid4()
    await _delete_field(ctx)
    assert await _start(ctx, 9, actor) == 7
    # Two portions, then it makes room for others and sends itself again.
    await jobs.clear_custom_field_values(
        ctx, **await _next_job(admin, ctx, service.CLEAR_VALUES_JOB)
    )
    assert await _with_value(admin, ctx.tenant_id) == 3
    await jobs.clear_custom_field_values(
        ctx, **await _next_job(admin, ctx, service.CLEAR_VALUES_JOB)
    )
    assert await _with_value(admin, ctx.tenant_id) == 0
    assert await _next_job(admin, ctx, service.CLEAR_VALUES_JOB) is None
    assert not await admin.fetchval(
        "SELECT count(*) FROM meta.deleted_custom_field WHERE tenant_id = $1", ctx.tenant_id
    )
    changes = await admin.fetch(
        "SELECT actor FROM audit.change_log WHERE tenant_id = $1 AND entity = 'tcf.item'"
        " AND lower(action) = 'update'",
        ctx.tenant_id,
    )
    # The first two belong to the request, which this test makes without a user.
    assert [row["actor"] for row in changes].count(actor) == 7
    assert len(changes) == 9


async def test_a_record_in_use_comes_with_a_later_pass(
    admin: asyncpg.Connection, ctx: DetachedContext
) -> None:
    items = await _items(admin, ctx.tenant_id, 3)
    await _delete_field(ctx)
    async with admin.transaction():
        await admin.execute("UPDATE tcf.item SET name = 'busy' WHERE id = $1", items[1])
        # It does not wait for the open transaction: this one would never end.
        assert await _start(ctx, 3) == 1
    assert await _with_value(admin, ctx.tenant_id) == 1
    await jobs.clear_custom_field_values(
        ctx, **await _next_job(admin, ctx, service.CLEAR_VALUES_JOB)
    )
    assert await _with_value(admin, ctx.tenant_id) == 0


async def test_clearing_stops_when_nobody_asks_for_it_any_more(
    admin: asyncpg.Connection, ctx: DetachedContext
) -> None:
    """A message that is delivered late must not touch a field created meanwhile."""
    await _items(admin, ctx.tenant_id, 2)
    await _delete_field(ctx)
    await jobs.clear_custom_field_values(ctx, ENTITY, "grade", str(UUID(int=0)))
    assert await _with_value(admin, ctx.tenant_id) == 2


async def test_a_field_created_again_meanwhile_keeps_its_values(
    admin: asyncpg.Connection, ctx: DetachedContext
) -> None:
    """The request to clear can have waited for the one that brought the field back."""
    await _items(admin, ctx.tenant_id, 2)
    await admin.execute(
        "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
        ' VALUES ($1, $2, \'custom_field\', \'{"name": "grade", "type": "data"}\')',
        ctx.tenant_id,
        ENTITY,
    )
    with pytest.raises(errors.ValidationError, match="delete it first"):
        await _start(ctx, 2)
    assert await _with_value(admin, ctx.tenant_id) == 2
