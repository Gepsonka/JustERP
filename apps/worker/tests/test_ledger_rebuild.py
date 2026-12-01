"""Tests for the nightly ledger balance rebuild job (issue #46).

``ledger_rebuild`` runs inside the runner's engine transaction
(``HandlerContext.connection``): it recomputes one tenant's balance
caches from the entries and reports drift. Each test builds the scratch
``t99.Flow`` ledger, posts, corrupts the cache, and runs the job the way
the runner does. Everything created is removed afterwards.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from typing import Any, cast
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from erp_core.db import engine_transaction_for_job
from erp_core.jobs import get_jobs, get_schedules
from erp_core.ledger import LedgerEntry, post_entries
from erp_worker.ledger import SCHEDULE_CRON, SCHEDULE_NAME, ledger_rebuild
from erp_worker.runner import HandlerContext, resolve_engine_dsn

ADMIN_DSN = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
)
WORKER_DSN = os.environ.get(
    "WORKER_DATABASE_URL",
    "postgresql://erp_worker:postgres@127.0.0.1:54322/postgres",
)
ENGINE_DSN = resolve_engine_dsn(WORKER_DSN)

pytestmark = pytest.mark.db


async def _ensure_flow(admin: asyncpg.Connection) -> None:
    """Scratch ``t99.Flow`` ledger (neutral movement entries, no business)."""
    await admin.execute("CREATE SCHEMA IF NOT EXISTS t99")
    await admin.execute("SELECT core.create_entity_table('t99', 'flow', false)")
    await admin.execute(
        "ALTER TABLE t99.flow"
        " ADD COLUMN IF NOT EXISTS region text,"
        " ADD COLUMN IF NOT EXISTS category text,"
        " ADD COLUMN IF NOT EXISTS qty numeric,"
        " ADD COLUMN IF NOT EXISTS amount numeric"
    )
    await admin.execute("SELECT core.apply_ledger_standards('t99', 'flow')")
    await admin.execute("SELECT core.create_entity_table('t99', 'flow_balance', false)")
    await admin.execute(
        "ALTER TABLE t99.flow_balance"
        " ADD COLUMN IF NOT EXISTS region text,"
        " ADD COLUMN IF NOT EXISTS category text,"
        " ADD COLUMN IF NOT EXISTS qty numeric NOT NULL DEFAULT 0,"
        " ADD COLUMN IF NOT EXISTS amount numeric NOT NULL DEFAULT 0"
    )
    await admin.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_flow_balance_dims"
        " ON t99.flow_balance (tenant_id, region, category)"
    )
    await admin.execute(
        "INSERT INTO meta.entity (key, module, table_name, label, is_submittable, definition)"
        " VALUES ('t99.Flow', 't99', 't99.flow', 'Flow', FALSE,"
        ' \'{"entity": "Flow", "ledger": {"dimensions": ["region", "category"],'
        ' "amounts": ["qty", "amount"], "allow_negative": false}}\'::jsonb)'
    )
    await admin.execute(
        "INSERT INTO meta.field"
        " (entity_key, fieldname, module, fieldtype, label, storage,"
        "  required, read_only, in_list_view, in_filter)"
        " VALUES"
        "  ('t99.Flow', 'region', 't99', 'data', 'Region', 'column',"
        "   TRUE, FALSE, TRUE, TRUE),"
        "  ('t99.Flow', 'category', 't99', 'data', 'Category', 'column',"
        "   TRUE, FALSE, TRUE, TRUE),"
        "  ('t99.Flow', 'qty', 't99', 'quantity', 'Qty', 'column',"
        "   TRUE, FALSE, FALSE, FALSE),"
        "  ('t99.Flow', 'amount', 't99', 'decimal', 'Amount', 'column',"
        "   TRUE, FALSE, FALSE, FALSE)"
    )


async def _drop_flow(admin: asyncpg.Connection) -> None:
    await admin.execute("DELETE FROM meta.field WHERE entity_key = 't99.Flow'")
    await admin.execute("DELETE FROM meta.entity WHERE key = 't99.Flow'")
    await admin.execute("DROP TABLE IF EXISTS t99.flow_balance")
    await admin.execute("DROP TABLE IF EXISTS t99.flow")


@pytest_asyncio.fixture
async def admin() -> AsyncIterator[asyncpg.Connection]:
    connection = await asyncpg.connect(ADMIN_DSN)
    try:
        yield connection
    finally:
        await connection.close()


@pytest_asyncio.fixture
async def engine_pool() -> AsyncIterator[asyncpg.Pool]:
    pool = await asyncpg.create_pool(ENGINE_DSN, min_size=1, max_size=2, statement_cache_size=0)
    try:
        yield pool
    finally:
        await pool.close()


@pytest_asyncio.fixture
async def tenant(admin: asyncpg.Connection) -> AsyncIterator[UUID]:
    await _ensure_flow(admin)
    tenant_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        "Ledger job",
        f"ledger-job-{tenant_id.hex[:12]}",
    )
    try:
        yield tenant_id
    finally:
        await admin.execute("DELETE FROM events.outbox WHERE tenant_id = $1", tenant_id)
        await admin.execute("DELETE FROM audit.change_log WHERE tenant_id = $1", tenant_id)
        await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
        await _drop_flow(admin)


async def _run_job(pool: asyncpg.Pool, tenant_id: UUID, **kwargs: Any) -> dict[str, Any]:
    """Run the job the way the runner does: inside an engine transaction."""
    async with engine_transaction_for_job(
        tenant_id=tenant_id, user_id=None, pool=pool
    ) as engine_tx:
        ctx = HandlerContext(
            tenant_id=tenant_id,
            event_id=uuid.uuid4(),
            connection=cast("asyncpg.Connection", engine_tx.connection),
        )
        return await ledger_rebuild(ctx, **kwargs)


def test_rebuild_schedule_registered() -> None:
    """The nightly rebuild is registered as job and schedule."""
    schedules = get_schedules()
    assert SCHEDULE_NAME in schedules.names
    spec, _ = schedules.get(SCHEDULE_NAME)
    assert spec.cron == SCHEDULE_CRON
    assert spec.queue == "default"
    assert SCHEDULE_NAME in get_jobs().names


async def test_job_rebuilds_cache_and_reports_drift(
    engine_pool: asyncpg.Pool, tenant: UUID
) -> None:
    """Postings, corruption, then the job: cache exact, drift counted."""
    source_id = uuid.uuid4()
    async with engine_transaction_for_job(tenant_id=tenant, pool=engine_pool) as tx:
        await post_entries(
            tx.connection,
            tenant_id=tenant,
            entity_key="t99.Flow",
            source_entity="t99.Source",
            source_id=source_id,
            entries=[
                LedgerEntry(
                    dimensions={"region": "north", "category": "a"},
                    amounts={"qty": 5, "amount": 50},
                )
            ],
        )
        await tx.connection.execute(
            "UPDATE t99.flow_balance SET qty = 0 WHERE tenant_id = $1", tenant
        )
    result = await _run_job(engine_pool, tenant)
    assert result["fixed"] == 1
    # Scoped to the scratch ledger: a build with a real ledger module reports that ledger too.
    scratch = [item for item in result["entities"] if item["entity"].startswith("t99.")]
    assert scratch == [
        {"entity": "t99.Flow", "checked": 1, "inserted": 0, "updated": 1, "deleted": 0, "fixed": 1}
    ]
    # A second run converges: the cache already matches the entries.
    again = await _run_job(engine_pool, tenant)
    assert again["fixed"] == 0


async def test_job_accepts_entity_filter(engine_pool: asyncpg.Pool, tenant: UUID) -> None:
    """``entity`` limits the run to one ledger; unknown names are 404."""
    result = await _run_job(engine_pool, tenant, entity="t99.Flow")
    assert [item["entity"] for item in result["entities"]] == ["t99.Flow"]
    from erp_core import errors

    with pytest.raises(errors.NotFound, match="Unknown entity"):
        await _run_job(engine_pool, tenant, entity="t99.Missing")
