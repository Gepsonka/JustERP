"""Tests for the daily custom-field index maintenance job (issue #173).

``custom_field_index_maintenance`` is a global ``@scheduled`` job: the
scheduler fans it out once per active tenant, but the work is global and
idempotent. Each test uses a random tenant id and removes everything it
creates, so the shared local database stays clean for other suites.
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
from erp_core.metadata import indexes
from erp_core.metadata.indexes import ensure_custom_field_index, ensure_list_index
from erp_core.testing.schema import create_entity_table
from erp_worker.indexes import (
    BUILD_CRON,
    BUILD_NAME,
    SCHEDULE_CRON,
    SCHEDULE_NAME,
    THRESHOLD_ENV_VAR,
    build_indexes,
    custom_field_index_maintenance,
    proposal_row_threshold,
)
from erp_worker.runner import DetachedContext, HandlerContext

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")
WORKER_DSN = os.environ.get(
    "DATABASE_URL",
    "postgresql://postgres:postgres@127.0.0.1:55433/justerp",
)
ENGINE_DSN = WORKER_DSN

pytestmark = pytest.mark.db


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


async def _run_index_maintenance(pool: asyncpg.Pool, tenant_id: UUID) -> dict[str, Any]:
    """Run the job the way the runner does: inside an engine transaction."""
    async with engine_transaction_for_job(
        tenant_id=tenant_id, user_id=None, pool=pool
    ) as engine_tx:
        ctx = HandlerContext(
            tenant_id=tenant_id,
            event_id=uuid.uuid4(),
            connection=cast("asyncpg.Connection", engine_tx.connection),
        )
        result: dict[str, Any] = await custom_field_index_maintenance(ctx)
        return result


def test_threshold_parsing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Unset, blank, negative and garbage values fall back to the default."""
    monkeypatch.delenv(THRESHOLD_ENV_VAR, raising=False)
    from erp_core.metadata.indexes import PROPOSAL_ROW_THRESHOLD

    assert proposal_row_threshold() == PROPOSAL_ROW_THRESHOLD
    monkeypatch.setenv(THRESHOLD_ENV_VAR, "1000")
    assert proposal_row_threshold() == 1000
    monkeypatch.setenv(THRESHOLD_ENV_VAR, " 0 ")
    assert proposal_row_threshold() == 0
    monkeypatch.setenv(THRESHOLD_ENV_VAR, "-5")
    assert proposal_row_threshold() == 0
    monkeypatch.setenv(THRESHOLD_ENV_VAR, "")
    assert proposal_row_threshold() == PROPOSAL_ROW_THRESHOLD
    monkeypatch.setenv(THRESHOLD_ENV_VAR, "many")
    assert proposal_row_threshold() == PROPOSAL_ROW_THRESHOLD


def test_index_maintenance_schedule_registered() -> None:
    """The job the worker scheduler fans out daily exists with its cron."""
    schedules = get_schedules()
    assert SCHEDULE_NAME in schedules.names
    spec, _ = schedules.get(SCHEDULE_NAME)
    assert spec.cron == SCHEDULE_CRON
    assert spec.queue == "default"
    assert SCHEDULE_NAME in get_jobs().names


def test_the_nightly_build_runs_outside_a_transaction() -> None:
    schedule, _ = get_schedules().get(BUILD_NAME)
    job, _ = get_jobs().get(BUILD_NAME)
    assert schedule.cron == BUILD_CRON
    assert not job.transaction


async def test_the_nightly_build_makes_what_an_upgrade_left_out(
    admin: asyncpg.Connection, engine_pool: asyncpg.Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The upgrade only registers the index of a large table (issue #499)."""
    await admin.execute("create schema if not exists tst")
    await create_entity_table(admin, "tst", "wbuild")
    try:
        with monkeypatch.context() as patched:
            patched.setattr(indexes, "_BUILD_AT_ONCE_BYTES", -1)
            name = await ensure_list_index(admin, "tst", "wbuild", "owner_id")
        usable = "select indisvalid from pg_index where indexrelid = to_regclass($1)"
        assert await admin.fetchval(usable, f"tst.{name}") is None
        context = DetachedContext(tenant_id=uuid.uuid4(), event_id=None, engine_pool=engine_pool)
        assert f"tst.{name}" in (await build_indexes(context))["built"]
        assert await admin.fetchval(usable, f"tst.{name}") is True
        assert f"tst.{name}" not in (await build_indexes(context))["built"]
    finally:
        await admin.execute("drop table tst.wbuild")
        await admin.execute("delete from core.managed_index where table_name = 'wbuild'")


async def test_maintenance_proposes_and_sweeps(
    admin: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A flagged custom field on a table above threshold is proposed once,
    then its index is swept when the customization is gone.
    """
    tenant_id = uuid.uuid4()
    # Threshold 0: every analyzed table counts, so the scratch table qualifies.
    monkeypatch.setenv(THRESHOLD_ENV_VAR, "0")
    await admin.execute("create schema if not exists tst")
    await create_entity_table(admin, "tst", "widx")
    await admin.execute("analyze tst.widx")
    await admin.execute(
        "insert into core.tenant (id, name, slug) values ($1, 'Widx', $2)",
        tenant_id,
        f"widx-{tenant_id.hex[:8]}",
    )
    await admin.execute(
        "insert into meta.entity (key, module, table_name, label)"
        " values ('tst.Widx', 'tst', 'tst.widx', 'Widx')"
    )
    await admin.execute(
        "insert into meta.customization (tenant_id, target, kind, payload)"
        " values ($1, 'tst.Widx', 'custom_field',"
        ' \'{"name": "tier", "type": "data", "in_filter": true}\')',
        tenant_id,
    )
    try:
        first = await _run_index_maintenance(engine_pool, tenant_id)
        assert first["proposed"] >= 1
        assert first["dropped"] == []
        pending = await admin.fetch(
            "select field_name, status from core.custom_field_index_proposal"
            " where tenant_id = $1 and table_name = 'widx'",
            tenant_id,
        )
        assert [(row["field_name"], row["status"]) for row in pending] == [("tier", "pending")]
        # Idempotent: the pending proposal is not proposed twice.
        second = await _run_index_maintenance(engine_pool, tenant_id)
        assert second["proposed"] == 0

        # An admin creates the index; removing the customization makes the
        # next run sweep it as orphaned.
        name = await ensure_custom_field_index(admin, "tst", "widx", "tier", "data", tenant_id)
        await admin.execute(
            "delete from meta.customization where tenant_id = $1 and payload ->> 'name' = 'tier'",
            tenant_id,
        )
        third = await _run_index_maintenance(engine_pool, tenant_id)
        assert third["dropped"] == [name]
    finally:
        await admin.execute("delete from meta.customization where tenant_id = $1", tenant_id)
        await admin.execute(
            "delete from core.custom_field_index_proposal where tenant_id = $1", tenant_id
        )
        await admin.execute(
            "delete from core.managed_index where schema_name = 'tst' and table_name = 'widx'"
        )
        await admin.execute("drop table if exists tst.widx")
        await admin.execute("delete from meta.entity where key = 'tst.Widx'")
        await admin.execute("delete from core.tenant where id = $1", tenant_id)
