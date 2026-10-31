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
from erp_worker.indexes import (
    SCHEDULE_CRON,
    SCHEDULE_NAME,
    THRESHOLD_ENV_VAR,
    custom_field_index_maintenance,
    proposal_row_threshold,
)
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
            connection=cast(asyncpg.Connection, engine_tx.connection),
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


async def test_maintenance_proposes_and_sweeps(
    admin: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A flagged custom field on a table above threshold is proposed once,
    then its index is swept when the customization is gone."""
    tenant_id = uuid.uuid4()
    # Threshold 0: every analyzed table counts, so the scratch table qualifies.
    monkeypatch.setenv(THRESHOLD_ENV_VAR, "0")
    await admin.execute("create schema if not exists tst")
    await admin.execute("select core.create_entity_table('tst', 'widx', false)")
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
        " '{\"name\": \"tier\", \"type\": \"data\", \"in_filter\": true}')",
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
        name = await admin.fetchval(
            "select core.ensure_custom_field_index('tst', 'widx', 'tier', 'data', $1)",
            tenant_id,
        )
        await admin.execute(
            "delete from meta.customization where tenant_id = $1"
            " and payload ->> 'name' = 'tier'",
            tenant_id,
        )
        third = await _run_index_maintenance(engine_pool, tenant_id)
        assert third["dropped"] == [name]
    finally:
        await admin.execute(
            "delete from meta.customization where tenant_id = $1", tenant_id
        )
        await admin.execute(
            "delete from core.custom_field_index_proposal where tenant_id = $1", tenant_id
        )
        await admin.execute(
            "delete from core.managed_index where schema_name = 'tst' and table_name = 'widx'"
        )
        await admin.execute("drop table if exists tst.widx")
        await admin.execute("delete from meta.entity where key = 'tst.Widx'")
        await admin.execute("delete from core.tenant where id = $1", tenant_id)


async def test_only_worker_role_may_execute_index_functions(
    admin: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
) -> None:
    """Creation stays admin-only; the worker proposes and sweeps only."""
    for signature in (
        "core.propose_custom_field_indexes(bigint)",
        "core.drop_orphan_custom_field_indexes()",
        "core.drop_field_index(text, text, text)",
        "core.drop_custom_field_index(text, text, text, uuid)",
    ):
        assert await admin.fetchval(
            "SELECT has_function_privilege('erp_worker', $1, 'EXECUTE')", signature
        )
        assert not await admin.fetchval(
            "SELECT has_function_privilege('erp_engine', $1, 'EXECUTE')", signature
        )
    for signature in (
        "core.ensure_field_index(text, text, text)",
        "core.ensure_custom_field_index(text, text, text, text, uuid)",
        "core.propose_custom_field_indexes(bigint)",
    ):
        assert not await admin.fetchval(
            "SELECT has_function_privilege('erp_engine', $1, 'EXECUTE')", signature
        )
        if "ensure_" in signature:
            assert not await admin.fetchval(
                "SELECT has_function_privilege('erp_worker', $1, 'EXECUTE')", signature
            )
    # The denial is real, not just catalog metadata.
    with pytest.raises(asyncpg.exceptions.InsufficientPrivilegeError):
        await engine_pool.fetchval("SELECT core.propose_custom_field_indexes(0)")
    with pytest.raises(asyncpg.exceptions.InsufficientPrivilegeError):
        await engine_pool.fetchval("SELECT core.drop_orphan_custom_field_indexes()")
