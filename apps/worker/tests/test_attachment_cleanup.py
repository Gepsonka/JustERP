"""Tests for the attachment orphan cleanup job (issue #34, ``ARCHITECTURE.md`` §20).

``attachment_cleanup`` is a daily ``@scheduled`` job, fanned out once per
active tenant. Each test uses a random tenant id and removes everything it
creates, so the shared local database stays clean for other suites. S3 is a
tiny in-process fake — no network, no RustFS (issue #34 rule).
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
from erp_worker.attachments import (
    SCHEDULE_CRON,
    SCHEDULE_NAME,
    attachment_cleanup,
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


class FakeS3:
    """Only what the cleanup job calls: sync ``delete_object``."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.deleted: list[str] = []

    def delete_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        del Bucket
        self.deleted.append(Key)
        self.objects.pop(Key, None)
        return {}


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


async def _run_cleanup(pool: asyncpg.Pool, tenant_id: UUID) -> dict[str, Any]:
    """Run the job the way the runner does: inside an engine transaction."""
    async with engine_transaction_for_job(
        tenant_id=tenant_id, user_id=None, pool=pool
    ) as engine_tx:
        ctx = HandlerContext(
            tenant_id=tenant_id,
            event_id=uuid.uuid4(),
            connection=cast("asyncpg.Connection", engine_tx.connection),
        )
        result: dict[str, Any] = await attachment_cleanup(ctx)
        return result


async def _seed_attachment(
    admin: asyncpg.Connection,
    tenant_id: UUID,
    *,
    status: str,
    key: str,
    created_days_ago: int,
) -> UUID:
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, 'cleanup-test', $2) "
        "ON CONFLICT (id) DO NOTHING",
        tenant_id,
        f"cleanup-{tenant_id}",
    )
    row = await admin.fetchrow(
        """INSERT INTO core.attachment
            (tenant_id, parent_entity, field_name, storage_key, filename,
             content_type, size_bytes, status, created_at)
            VALUES ($1, 'test.Widget', NULL, $2, 'old.bin',
             'application/octet-stream', 4, $3,
             now() - make_interval(days => $4))
            RETURNING id""",
        tenant_id,
        key,
        status,
        created_days_ago,
    )
    assert row is not None
    return cast("UUID", row["id"])


def test_cleanup_schedule_registered() -> None:
    """The job the worker scheduler fans out daily exists with its cron."""
    schedules = get_schedules()
    assert SCHEDULE_NAME in schedules.names
    spec, _ = schedules.get(SCHEDULE_NAME)
    assert spec.cron == SCHEDULE_CRON
    assert spec.queue == "default"
    assert SCHEDULE_NAME in get_jobs().names


async def test_cleanup_skips_without_s3(
    engine_pool: asyncpg.Pool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No endpoint/bucket configured: the job logs and skips, never raising."""
    monkeypatch.delenv("S3_ENDPOINT_URL", raising=False)
    monkeypatch.delenv("S3_BUCKET", raising=False)
    result = await _run_cleanup(engine_pool, uuid.uuid4())
    assert result == {"skipped": "s3_not_configured"}


async def test_cleanup_purges_expired_pending_only(
    admin: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An old pending upload goes (object + row); a fresh one is kept."""
    from erp_worker import attachments as job

    fake = FakeS3()
    tenant_id = uuid.uuid4()
    old_key = f"t/{tenant_id}/old"
    fresh_key = f"t/{tenant_id}/fresh"
    fake.objects[old_key] = b"old!"
    fake.objects[fresh_key] = b"fresh!"
    # The job skips when no endpoint or bucket is configured: set both so the test does not
    # depend on whatever S3 settings the environment happens to export.
    monkeypatch.setenv("S3_ENDPOINT_URL", "http://s3.fake.test")
    monkeypatch.setenv("S3_BUCKET", "fake-bucket")
    monkeypatch.setattr(job, "get_s3_client", lambda settings: fake)

    old_id = await _seed_attachment(
        admin, tenant_id, status="pending", key=old_key, created_days_ago=2
    )
    fresh_id = await _seed_attachment(
        admin, tenant_id, status="pending", key=fresh_key, created_days_ago=0
    )

    try:
        result = await _run_cleanup(engine_pool, tenant_id)
        assert result["pending"] == 1
        assert result["skipped"] == 0
        assert fake.deleted == [old_key]
        assert fresh_key in fake.objects
        assert (
            await admin.fetchval("SELECT count(*) FROM core.attachment WHERE id = $1", old_id) == 0
        )
        assert (
            await admin.fetchval("SELECT count(*) FROM core.attachment WHERE id = $1", fresh_id)
            == 1
        )
    finally:
        await admin.execute("DELETE FROM core.attachment WHERE tenant_id = $1", tenant_id)
        await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
