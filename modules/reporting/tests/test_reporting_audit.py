"""Deleting a report nulls its runs' link by FK: the kernel audits that (issue #357).

``reporting.report_run.report_id`` references ``reporting.report`` with
``ON DELETE SET NULL``. Postgres nulls it past the write layer, so the
kernel's cascade audit logs each run as an ``update`` of ``report_id`` from
the report's delete.
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import AsyncIterator
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from erp_core.db import close_pool, engine_transaction_for_job
from erp_core.sdk import Table, delete

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")

pytestmark = pytest.mark.db

_REPORT = Table("reporting.report", columns=("title",), register=False)


@pytest_asyncio.fixture
async def report() -> AsyncIterator[dict[str, UUID]]:
    admin = await asyncpg.connect(ADMIN_DSN)
    ids = {"tenant": uuid.uuid4(), "report": uuid.uuid4(), "run": uuid.uuid4()}
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, 'Reports 357', $2)",
        ids["tenant"],
        f"rep357-{ids['tenant'].hex[:12]}",
    )
    await admin.execute(
        "INSERT INTO reporting.report (id, tenant_id, name, title, entity_key)"
        " VALUES ($1, $2, 'REP-357', 'Audited', 'crm.Customer')",
        ids["report"],
        ids["tenant"],
    )
    await admin.execute(
        "INSERT INTO reporting.report_run "
        " (id, tenant_id, name, report_id, entity_key, expires_at)"
        " VALUES ($1, $2, 'RUN-357', $3, 'crm.Customer', now())",
        ids["run"],
        ids["tenant"],
        ids["report"],
    )
    try:
        yield ids
    finally:
        await admin.execute("DELETE FROM reporting.report_run WHERE tenant_id = $1", ids["tenant"])
        await admin.execute("DELETE FROM reporting.report WHERE tenant_id = $1", ids["tenant"])
        await admin.execute("DELETE FROM audit.change_log WHERE tenant_id = $1", ids["tenant"])
        await admin.execute("DELETE FROM core.tenant WHERE id = $1", ids["tenant"])
        await admin.close()
        await close_pool()


async def test_deleting_a_report_audits_the_nulled_runs(report: dict[str, UUID]) -> None:
    async with engine_transaction_for_job(tenant_id=report["tenant"]) as tx:
        await delete(tx.connection, _REPORT, report["report"])
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        row = await admin.fetchrow(
            "SELECT action, diff FROM audit.change_log"
            " WHERE tenant_id = $1 AND entity = 'reporting.report_run' AND document_id = $2",
            report["tenant"],
            report["run"],
        )
        nulled = await admin.fetchval(
            "SELECT report_id FROM reporting.report_run WHERE id = $1", report["run"]
        )
    finally:
        await admin.close()
    assert nulled is None
    assert row is not None
    assert row["action"] == "update"
    assert json.loads(row["diff"]) == {"report_id": {"old": str(report["report"]), "new": None}}
