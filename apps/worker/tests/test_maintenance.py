"""Tests for the daily audit partition maintenance job (issue #28).

``audit_maintenance`` is a global ``@scheduled`` job: the scheduler fans it
out once per active tenant, but the work is tenant-independent and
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
from erp_worker.maintenance import (
    PARTITIONS_AHEAD,
    RETENTION_ENV_VAR,
    SCHEDULE_CRON,
    SCHEDULE_NAME,
    audit_maintenance,
    retention_months,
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


async def _run_maintenance(pool: asyncpg.Pool, tenant_id: UUID) -> dict[str, Any]:
    """Run the job the way the runner does: inside an engine transaction."""
    async with engine_transaction_for_job(
        tenant_id=tenant_id, user_id=None, pool=pool
    ) as engine_tx:
        ctx = HandlerContext(
            tenant_id=tenant_id,
            event_id=uuid.uuid4(),
            connection=cast("asyncpg.Connection", engine_tx.connection),
        )
        result: dict[str, Any] = await audit_maintenance(ctx)
        return result


def test_retention_months_parsing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Unset, blank, negative and garbage values all mean keep forever."""
    monkeypatch.delenv(RETENTION_ENV_VAR, raising=False)
    assert retention_months() == 0
    monkeypatch.setenv(RETENTION_ENV_VAR, "6")
    assert retention_months() == 6
    monkeypatch.setenv(RETENTION_ENV_VAR, " 3 ")
    assert retention_months() == 3
    monkeypatch.setenv(RETENTION_ENV_VAR, "-2")
    assert retention_months() == 0
    monkeypatch.setenv(RETENTION_ENV_VAR, "")
    assert retention_months() == 0
    monkeypatch.setenv(RETENTION_ENV_VAR, "forever")
    assert retention_months() == 0


def test_maintenance_schedule_registered() -> None:
    """The job the worker scheduler fans out daily exists with its cron."""
    schedules = get_schedules()
    assert SCHEDULE_NAME in schedules.names
    spec, _ = schedules.get(SCHEDULE_NAME)
    assert spec.cron == SCHEDULE_CRON
    assert spec.queue == "default"
    assert SCHEDULE_NAME in get_jobs().names


async def test_maintenance_ensures_partitions_without_retention(
    admin: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Default run (no env): ensures current + ahead, drops nothing."""
    monkeypatch.delenv(RETENTION_ENV_VAR, raising=False)
    tenant_id = uuid.uuid4()
    first = await _run_maintenance(engine_pool, tenant_id)
    second = await _run_maintenance(engine_pool, tenant_id)

    assert first["retention"] == 0
    assert first["dropped"] == []
    # Idempotent: back-to-back runs converge; nothing is created twice.
    assert second["created"] == []
    assert second["dropped"] == []
    # The guaranteed window exists afterwards regardless of prior state
    # (the migration pre-creates it, so `created` may already be empty).
    expected = {
        row["name"]
        for row in await admin.fetch(
            "SELECT 'change_log_' || to_char(m, 'YYYY_MM') AS name FROM generate_series("
            " date_trunc('month', now()),"
            " date_trunc('month', now()) + make_interval(months => $1),"
            " interval '1 month') AS m",
            PARTITIONS_AHEAD,
        )
    }
    have = {
        row["relname"]
        for row in await admin.fetch(
            "SELECT relname FROM pg_class WHERE relname LIKE 'change_log\\_%'"
        )
    }
    assert expected <= have

    assert (
        await admin.fetchval("SELECT count(*) FROM pg_class WHERE relname = 'change_log_default'")
        == 1
    )


async def test_maintenance_drops_only_expired_partitions(
    admin: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Retention > 0 drops whole staged old months, never current/default."""
    monkeypatch.setenv(RETENTION_ENV_VAR, "1")
    tenant_id = uuid.uuid4()
    staged = "audit.change_log_1999_01"
    await admin.execute(
        "CREATE TABLE audit.change_log_1999_01"
        " PARTITION OF audit.change_log"
        " FOR VALUES FROM ('1999-01-01') TO ('1999-02-01')"
    )
    try:
        result = await _run_maintenance(engine_pool, tenant_id)
    finally:
        await admin.execute(f"DROP TABLE IF EXISTS {staged}")

    assert result["retention"] == 1
    assert result["dropped"] == ["change_log_1999_01"]
    assert (
        await admin.fetchval("SELECT count(*) FROM pg_class WHERE relname = 'change_log_1999_01'")
        == 0
    )
    # The live partitions survive the retention run.
    assert (
        await admin.fetchval(
            "SELECT count(*) FROM pg_class"
            " WHERE relname = 'change_log_' || to_char(date_trunc('month', now()), 'YYYY_MM')"
        )
        == 1
    )
    assert (
        await admin.fetchval("SELECT count(*) FROM pg_class WHERE relname = 'change_log_default'")
        == 1
    )


async def test_only_worker_role_may_execute_maintenance_functions(
    admin: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
) -> None:
    """The engine stays append-only: only the worker role runs these."""
    for signature in ("audit.ensure_partitions(int)", "audit.drop_expired_partitions(int)"):
        assert await admin.fetchval(
            "SELECT has_function_privilege('erp_worker', $1, 'EXECUTE')", signature
        )
        assert not await admin.fetchval(
            "SELECT has_function_privilege('erp_engine', $1, 'EXECUTE')", signature
        )
        assert not await admin.fetchval(
            "SELECT has_function_privilege('anon', $1, 'EXECUTE')", signature
        )
        assert not await admin.fetchval(
            "SELECT has_function_privilege('authenticated', $1, 'EXECUTE')", signature
        )
    # The denial is real, not just catalog metadata: the engine role gets
    # permission denied when it tries. The passing runs above therefore
    # prove the job used its own worker connection, never ctx.connection.
    with pytest.raises(asyncpg.exceptions.InsufficientPrivilegeError):
        await engine_pool.fetchval("SELECT audit.ensure_partitions(1)")
    with pytest.raises(asyncpg.exceptions.InsufficientPrivilegeError):
        await engine_pool.fetchval("SELECT audit.drop_expired_partitions(0)")
