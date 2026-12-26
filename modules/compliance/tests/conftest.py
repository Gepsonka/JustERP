"""Pytest fixtures for the compliance module tests (issue #71).

Helpers live in :mod:`compliance_testkit` (uniquely named so combined
runs resolve them); this file only wires per-test fixtures: the
two-tenant seed, the engine/side pool lifecycle and the test deadline.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import asyncpg
import pytest_asyncio
from compliance_testkit import (
    ADMIN_DSN,
    _add_user,
    _enable,
    _make_member,
    drop_t71,
    ensure_t71,
)
from erp_core.db import close_pool
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.testing import delete_identity_user


@pytest_asyncio.fixture
async def seed() -> AsyncIterator[dict[str, Any]]:
    """Two tenants with data plus a module-less tenant; cleaned up afterwards."""
    admin = await asyncpg.connect(ADMIN_DSN)
    await ensure_t71(admin)
    tenant_a = await _make_member(admin, "a", ["Tenant Admin"])
    tenant_b = await _make_member(admin, "b", ["Tenant Admin"])
    tenant_c = await _make_member(admin, "c", ["Tenant Admin"])
    # A non-admin member of tenant A (for the 403 tests).
    visitor_a = await _add_user(admin, tenant_a["tenant_id"], "a-visitor", "Visitor")
    await _enable(admin, tenant_a["tenant_id"], "compliance", "t71")
    await _enable(admin, tenant_b["tenant_id"], "compliance", "t71")
    await _enable(admin, tenant_c["tenant_id"], "compliance")
    try:
        yield {
            "tenant_a": tenant_a,
            "tenant_b": tenant_b,
            "tenant_c": tenant_c,
            "visitor_a": visitor_a,
        }
    finally:
        try:
            tenants = (tenant_a, tenant_b, tenant_c)
            # Scratch tables first: TRUNCATE bypasses the lifecycle delete
            # guard (non-draft scratch rows cannot be hard-deleted); they
            # exist only for these tests, and tenants here are per-test.
            # In one statement, because the lines reference their person.
            with contextlib.suppress(asyncpg.UndefinedTableError):
                await admin.execute("TRUNCATE t71.line, t71.note, t71.person")
            # The append-only log rejects every DELETE (cascaded or not), so
            # clean it with replication-role bypass, tenant-scoped, restored
            # immediately afterwards.
            await admin.execute("SET session_replication_role = replica")
            try:
                for tenant in tenants:
                    await admin.execute(
                        "DELETE FROM compliance.anonymization_log WHERE tenant_id = $1",
                        tenant["tenant_id"],
                    )
            finally:
                await admin.execute("SET session_replication_role = DEFAULT")
            for tenant in tenants:
                for table in (
                    "core.company",
                    "core.naming_counter",
                    "events.outbox",
                    "core.user_role",
                    "core.role",
                    "audit.change_log",
                    "compliance.export_job",
                    # Log rows cascade from their run (the log is append-only:
                    # updates and deletes are rejected, so never delete directly).
                    "compliance.anonymization_run",
                ):
                    with contextlib.suppress(asyncpg.UndefinedTableError):
                        await admin.execute(
                            "DELETE FROM " + table + " WHERE tenant_id = $1",
                            tenant["tenant_id"],
                        )
            # All tenant user rows first -- including users individual tests
            # added after the fixture members -- then tenants, then auth
            # identities. Anything left pointing at a scratch tenant blocks
            # its delete through fk_user_active_tenant_id.
            leftover: list[UUID] = []
            for tenant in tenants:
                rows = await admin.fetch(
                    'SELECT id FROM core."user" WHERE active_tenant_id = $1',
                    tenant["tenant_id"],
                )
                leftover.extend(row["id"] for row in rows)
            for user_id in leftover:
                await admin.execute('DELETE FROM core."user" WHERE id = $1', user_id)
            for tenant in tenants:
                await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant["tenant_id"])
            for user_id in leftover:
                await delete_identity_user(admin, user_id)
        finally:
            await drop_t71(admin)
            invalidate_all_cached()
            await admin.close()


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
    yield
    await close_pool()
    # The compliance side channel has its own pool (never the request
    # pool): same per-test lifecycle, or foreign-loop connections leak
    # into the next test and fail under concurrency.
    from erp_compliance.common import close_side_pool

    await close_side_pool()


@pytest_asyncio.fixture(autouse=True)
async def _test_deadline() -> AsyncIterator[None]:
    """Bound every test: a lock-wait regression fails instead of hanging."""
    async with asyncio.timeout(300):
        yield
