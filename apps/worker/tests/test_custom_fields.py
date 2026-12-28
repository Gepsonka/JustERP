"""The worker's part of deleting a custom field (issue #482).

The index goes right after the deletion, the values in portions: each its own
transaction, so a record that is in use holds up neither the others nor itself.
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
import pytest
import pytest_asyncio
from erp_core import errors
from erp_core.db import engine_transaction_for_job
from erp_core.events import EventHandlerRegistry
from erp_core.jobs import get_jobs, get_schedules
from erp_core.kernel.catalog_hooks import mark_catalog_hooks_stale
from erp_core.metadata import custom_fields as service
from erp_core.metadata.indexes import ensure_custom_field_index
from erp_core.testing.schema import create_entity_table
from erp_worker import custom_fields as jobs
from erp_worker.runner import DetachedContext, HandlerContext, process_message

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
            field={"name": "grade", "type": "data"},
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
    return None if message is None else json.loads(message)["payload"]["kwargs"]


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


async def _indexed_field(admin: asyncpg.Connection, tenant_id: UUID) -> str:
    """The index of a filterable field that is deleted right after; its name."""
    field = await admin.fetchval(
        "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
        ' VALUES ($1, $2, \'custom_field\', \'{"name": "grade", "type": "data",'
        ' "in_filter": true}\') RETURNING id',
        tenant_id,
        ENTITY,
    )
    name = await ensure_custom_field_index(admin, "tcf", "item", "grade", "data", tenant_id)
    await admin.execute("DELETE FROM meta.customization WHERE id = $1", field)
    return name


async def test_the_index_goes_with_the_field(
    admin: asyncpg.Connection, ctx: DetachedContext
) -> None:
    name = await _indexed_field(admin, ctx.tenant_id)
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


async def _restart(ctx: DetachedContext) -> list[str]:
    async with engine_transaction_for_job(tenant_id=ctx.tenant_id, pool=ctx.engine_pool) as tx:
        result: dict[str, list[str]] = await jobs.restart_lost_clearings(
            HandlerContext(tenant_id=ctx.tenant_id, event_id=None, connection=tx.connection)
        )
    return result["restarted"]


async def test_a_clearing_whose_job_is_gone_goes_on_at_night(
    admin: asyncpg.Connection, ctx: DetachedContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    schedules = get_schedules()
    spec, _ = schedules.get(jobs.RESTART_SCHEDULE)
    assert spec.cron == jobs.RESTART_CRON
    assert jobs.RESTART_SCHEDULE in get_jobs().names

    monkeypatch.setattr(service, "PORTION", 1)
    await _items(admin, ctx.tenant_id, 3)
    await _delete_field(ctx)
    assert await _restart(ctx) == []  # nobody asked for a clearing
    assert await _start(ctx, 3) == 2
    assert await _restart(ctx) == []  # its job waits
    await admin.execute(
        "UPDATE queue.q_default SET message = jsonb_set(message, '{attempts}', '2')"
        " WHERE message ->> 'tenant_id' = $1",
        str(ctx.tenant_id),
    )
    assert await _restart(ctx) == []  # its job waits to be tried again
    await admin.execute(
        "UPDATE queue.q_default SET vt = now() + interval '1 hour'"
        " WHERE message ->> 'tenant_id' = $1",
        str(ctx.tenant_id),
    )
    assert await _restart(ctx) == []  # its job is at work

    assert await _next_job(admin, ctx, service.CLEAR_VALUES_JOB) is not None  # lost
    assert await _restart(ctx) == [f"{ENTITY}.grade"]
    assert await _restart(ctx) == []
    await jobs.clear_custom_field_values(
        ctx, **await _next_job(admin, ctx, service.CLEAR_VALUES_JOB)
    )
    assert await _with_value(admin, ctx.tenant_id) == 0


async def test_lines_of_a_document_that_is_being_saved_come_later(
    admin: asyncpg.Connection, ctx: DetachedContext
) -> None:
    """Whoever holds the document may write its lines next: waiting for it is a deadlock."""
    await create_entity_table(admin, "tcf", "line", parent="item")
    await admin.execute(
        "INSERT INTO meta.entity (key, module, table_name, label, is_child)"
        " VALUES ('tcf.Line', 'tcf', 'tcf.line', 'Line', TRUE)"
    )
    try:
        await admin.execute(
            "UPDATE meta.entity SET definition ="
            ' \'{"fields": [{"name": "rows", "type": "table", "target": "tcf.Line"}]}\''
            " WHERE key = $1",
            ENTITY,
        )
        mark_catalog_hooks_stale()
        saved, idle = await _items(admin, ctx.tenant_id, 2)
        for parent in (saved, idle):
            await admin.execute(
                "INSERT INTO tcf.line (tenant_id, parent_id, parent_field, idx, custom)"
                " VALUES ($1, $2, 'rows', 0, '{\"grade\": \"a\"}')",
                ctx.tenant_id,
                parent,
            )
        left = "SELECT array_agg(parent_id) FROM tcf.line WHERE tenant_id = $1 AND custom ? 'grade'"

        async def clear() -> UUID | None:
            async with engine_transaction_for_job(
                tenant_id=ctx.tenant_id, pool=ctx.engine_pool
            ) as tx:
                # Only so that a clearing that does wait fails, instead of hanging.
                await tx.connection.execute("SET LOCAL lock_timeout = '3s'")
                return await service.clear_portion(
                    tx.connection, tenant_id=ctx.tenant_id, entity_key="tcf.Line", name="grade"
                )

        async with engine_transaction_for_job(tenant_id=ctx.tenant_id, pool=ctx.engine_pool) as tx:
            await service.field_deleted(
                tx.connection,
                tenant_id=ctx.tenant_id,
                entity_key="tcf.Line",
                field={"name": "grade", "type": "data"},
                actor=None,
            )
        await admin.execute(
            "UPDATE meta.deleted_custom_field SET clearing_records = 2 WHERE tenant_id = $1",
            ctx.tenant_id,
        )
        async with admin.transaction():
            await admin.execute("UPDATE tcf.item SET name = 'busy' WHERE id = $1", saved)
            assert await clear() is not None
            assert await admin.fetchval(left, ctx.tenant_id) == [saved]
            await admin.execute("UPDATE tcf.line SET idx = 1 WHERE parent_id = $1", saved)
        assert await clear() is None
        assert await admin.fetchval(left, ctx.tenant_id) is None
    finally:
        await admin.execute("DELETE FROM meta.entity WHERE key = 'tcf.Line'")


async def test_a_field_created_during_a_portion_keeps_its_values(
    admin: asyncpg.Connection, ctx: DetachedContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The portion has seen the field deleted; the new field waits until it is done."""
    (item,) = await _items(admin, ctx.tenant_id, 1)
    await _delete_field(ctx)
    await admin.execute(
        "UPDATE meta.deleted_custom_field SET clearing_records = 1 WHERE tenant_id = $1",
        ctx.tenant_id,
    )
    await admin.execute("UPDATE tcf.item SET custom = '{}' WHERE id = $1", item)

    async def create_field_and_save() -> None:
        async with engine_transaction_for_job(tenant_id=ctx.tenant_id, pool=ctx.engine_pool) as tx:
            await service.check_new_field(
                tx.connection,
                tenant_id=ctx.tenant_id,
                entity_key=ENTITY,
                name="grade",
                fieldtype="int",
            )
            await tx.connection.execute(
                "UPDATE tcf.item SET custom = '{\"grade\": 5}' WHERE id = $1 AND tenant_id = $2",
                item,
                ctx.tenant_id,
            )

    creating: list[asyncio.Task[None]] = []
    table = service._Name.table

    async def table_after_the_creation_started(field: service._Name) -> str:
        """Between the portion's look at the deleted field and its look for records."""
        if not creating:
            portion = await field.connection.fetchval("SELECT pg_backend_pid()")
            creating.append(asyncio.create_task(create_field_and_save()))
            blocked = (
                "SELECT EXISTS (SELECT 1 FROM pg_stat_activity"
                " WHERE $1 = ANY(pg_blocking_pids(pid)))"
            )
            while not creating[0].done() and not await admin.fetchval(blocked, portion):  # noqa: ASYNC110
                await asyncio.sleep(0.01)
        return await table(field)

    monkeypatch.setattr(service._Name, "table", table_after_the_creation_started)
    await jobs.clear_custom_field_values(ctx, ENTITY, "grade", str(UUID(int=0)))
    await creating[0]
    stored = await admin.fetchval("SELECT custom FROM tcf.item WHERE id = $1", item)
    assert json.loads(stored) == {"grade": 5}


async def _work_off(admin: asyncpg.Connection, ctx: DetachedContext) -> list[str]:
    """Let the runner take the tenant's messages, the oldest first; their handlers."""
    ran: list[str] = []
    while row := await admin.fetchrow(
        "SELECT msg_id, message FROM queue.q_default WHERE message ->> 'tenant_id' = $1"
        " ORDER BY msg_id LIMIT 1",
        str(ctx.tenant_id),
    ):
        body = json.loads(row["message"])
        await process_message(
            admin,
            ctx.engine_pool,
            queue="default",
            queue_msg_id=row["msg_id"],
            body=body,
            handlers=EventHandlerRegistry(),
            jobs=get_jobs(),
        )
        ran.append(body["handler"])
        assert len(ran) < 10, "a message keeps coming back"
    return ran


async def test_both_jobs_run_through_the_runner(
    admin: asyncpg.Connection, ctx: DetachedContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What the deletion sends is what the worker's functions take (#598)."""
    monkeypatch.setattr(service, "PORTION", 2)
    monkeypatch.setattr(jobs, "PORTIONS_PER_RUN", 2)
    index = await _indexed_field(admin, ctx.tenant_id)
    await _items(admin, ctx.tenant_id, 9)
    await _delete_field(ctx)
    await _start(ctx, 9)
    assert await _work_off(admin, ctx) == [
        service.DROP_INDEX_JOB,
        service.CLEAR_VALUES_JOB,
        service.CLEAR_VALUES_JOB,
    ]
    assert await _with_value(admin, ctx.tenant_id) == 0
    assert await admin.fetchval("SELECT to_regclass($1)", f"tcf.{index}") is None
    assert not await admin.fetchval(
        "SELECT count(*) FROM events.dead_letters WHERE tenant_id = $1", ctx.tenant_id
    )
