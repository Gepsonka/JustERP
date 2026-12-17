"""Tests for the daily audit partition maintenance job (issues #28 and #357).

``audit_maintenance`` is a global ``@scheduled`` job: the scheduler fans it
out once per active tenant, but the work is tenant-independent and
idempotent. Each test uses a random tenant id and removes everything it
creates, so the shared local database stays clean for other suites.
"""

from __future__ import annotations

import asyncio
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
    drop_expired_partitions,
    ensure_partitions,
    retention_months,
)
from erp_worker.runner import HandlerContext, resolve_engine_dsn

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")
WORKER_DSN = os.environ.get(
    "WORKER_DATABASE_URL",
    "postgresql://erp_worker:postgres@127.0.0.1:55433/justerp",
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
    # Partitions are the worker's (it creates them, migration 0071 hands it
    # the rest), so a staged one is too.
    await admin.execute(f"ALTER TABLE {staged} OWNER TO erp_worker")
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


async def test_partition_ddl_runs_as_the_worker_never_the_engine(
    admin: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
) -> None:
    """The worker owns the partitions; the engine stays append-only and DDL-free."""
    assert (
        await admin.fetchval(
            "SELECT pg_get_userbyid(relowner) FROM pg_class"
            " WHERE oid = 'audit.change_log'::regclass"
        )
        == "erp_worker"
    )
    # The engine role cannot run the maintenance: creating or dropping a
    # partition needs ownership. The passing runs above therefore prove the
    # job used its own worker connection, never ctx.connection.
    async with engine_pool.acquire() as engine:
        with pytest.raises(asyncpg.exceptions.InsufficientPrivilegeError):
            await ensure_partitions(engine, 120)
        with pytest.raises(asyncpg.exceptions.InsufficientPrivilegeError):
            await engine.execute(
                "CREATE TABLE audit.change_log_1998_01 PARTITION OF audit.change_log"
                " FOR VALUES FROM ('1998-01-01') TO ('1998-02-01')"
            )


async def test_ensure_partitions_creates_the_missing_months(admin: asyncpg.Connection) -> None:
    """A month beyond the window is created once, then found."""
    worker = await asyncpg.connect(WORKER_DSN)
    far = await admin.fetchval(
        "SELECT 'change_log_' || to_char(date_trunc('month', now())"
        " + make_interval(months => 9), 'YYYY_MM')"
    )
    try:
        await admin.execute(f"DROP TABLE IF EXISTS audit.{far}")
        created = await ensure_partitions(worker, 9)
        assert far in created
        assert await ensure_partitions(worker, 9) == []
        bound = await admin.fetchval(
            "SELECT pg_get_expr(c.relpartbound, c.oid) FROM pg_class c WHERE relname = $1", far
        )
        assert bound.startswith("FOR VALUES FROM (")
        with pytest.raises(ValueError, match="months_ahead"):
            await ensure_partitions(worker, -1)
    finally:
        await admin.execute(f"DROP TABLE IF EXISTS audit.{far}")
        await worker.close()


async def test_drop_expired_partitions_keeps_the_retention_window(
    admin: asyncpg.Connection,
) -> None:
    """Retention 0/None keeps all; retention N drops whole older months only."""
    worker = await asyncpg.connect(WORKER_DSN)
    try:
        await worker.execute(
            "CREATE TABLE audit.change_log_1999_03 PARTITION OF audit.change_log"
            " FOR VALUES FROM ('1999-03-01') TO ('1999-04-01')"
        )
        assert await drop_expired_partitions(worker, 0) == []
        assert await drop_expired_partitions(worker, None) == []
        assert await drop_expired_partitions(worker, -3) == []
        dropped = await drop_expired_partitions(worker, 2)
        assert "change_log_1999_03" in dropped
        assert "change_log_default" not in dropped
        current = await admin.fetchval(
            "SELECT 'change_log_' || to_char(date_trunc('month', now()), 'YYYY_MM')"
        )
        assert current not in dropped
        assert (
            await admin.fetchval(
                "SELECT count(*) FROM pg_class WHERE relname IN ('change_log_1999_03', $1)", current
            )
            == 1
        )
    finally:
        await admin.execute("DROP TABLE IF EXISTS audit.change_log_1999_03")
        await worker.close()


async def test_concurrent_maintenance_runs_converge(admin: asyncpg.Connection) -> None:
    """Fan-out runs at once: one creates, one drops, neither fails (they serialize)."""
    far = await admin.fetchval(
        "SELECT 'change_log_' || to_char(date_trunc('month', now())"
        " + make_interval(months => 10), 'YYYY_MM')"
    )
    workers = [await asyncpg.connect(WORKER_DSN) for _ in range(2)]
    try:
        await admin.execute(f"DROP TABLE IF EXISTS audit.{far}")
        await workers[0].execute(
            "CREATE TABLE audit.change_log_1999_05 PARTITION OF audit.change_log"
            " FOR VALUES FROM ('1999-05-01') TO ('1999-06-01')"
        )
        created = await asyncio.gather(*(ensure_partitions(w, 10) for w in workers))
        assert sorted(name for names in created for name in names if name == far) == [far]
        dropped = await asyncio.gather(*(drop_expired_partitions(w, 2) for w in workers))
        assert [name for names in dropped for name in names].count("change_log_1999_05") == 1
    finally:
        await admin.execute("DROP TABLE IF EXISTS audit.change_log_1999_05")
        await admin.execute(f"DROP TABLE IF EXISTS audit.{far}")
        for worker in workers:
            await worker.close()


@pytest.mark.parametrize("retention", [1, 3])
async def test_retention_keeps_the_window_and_drops_older_months(
    admin: asyncpg.Connection, retention: int
) -> None:
    """Retention N keeps month -(N-1) (the cutoff is its start) and drops month -N."""
    worker = await asyncpg.connect(WORKER_DSN)
    months = await admin.fetch(
        "SELECT 'change_log_' || to_char(m, 'YYYY_MM') AS name, m::text AS lower,"
        " (m + interval '1 month')::text AS upper"
        " FROM unnest(ARRAY[date_trunc('month', now()) - make_interval(months => $1 - 1),"
        " date_trunc('month', now()) - make_interval(months => $1)]) AS m",
        retention,
    )
    staged: list[str] = []
    try:
        for row in months:
            exists = await admin.fetchval(
                "SELECT count(*) FROM pg_class WHERE relname = $1", row["name"]
            )
            if not exists:
                await worker.execute(
                    f"CREATE TABLE audit.{row['name']} PARTITION OF audit.change_log"
                    f" FOR VALUES FROM ('{row['lower']}') TO ('{row['upper']}')"
                )
                staged.append(str(row["name"]))
        kept, expired = (str(row["name"]) for row in months)
        dropped = await drop_expired_partitions(worker, retention)
        assert expired in dropped
        assert kept not in dropped
        assert await admin.fetchval("SELECT count(*) FROM pg_class WHERE relname = $1", kept) == 1
    finally:
        for name in staged:
            await admin.execute(f"DROP TABLE IF EXISTS audit.{name}")
        await worker.close()


async def test_ensure_partitions_creates_a_missing_default(admin: asyncpg.Connection) -> None:
    """Without a DEFAULT partition the job creates one (the old one is put back)."""
    worker = await asyncpg.connect(WORKER_DSN)
    try:
        await worker.execute(
            "ALTER TABLE audit.change_log DETACH PARTITION audit.change_log_default"
        )
        await worker.execute(
            "ALTER TABLE audit.change_log_default RENAME TO change_log_default_357"
        )
        try:
            assert "change_log_default" in await ensure_partitions(worker, 0)
            assert await ensure_partitions(worker, 0) == []
        finally:
            await worker.execute(
                "ALTER TABLE audit.change_log DETACH PARTITION audit.change_log_default"
            )
            await worker.execute("DROP TABLE audit.change_log_default")
            await worker.execute(
                "ALTER TABLE audit.change_log_default_357 RENAME TO change_log_default"
            )
            await worker.execute(
                "ALTER TABLE audit.change_log ATTACH PARTITION audit.change_log_default DEFAULT"
            )
    finally:
        await worker.close()
