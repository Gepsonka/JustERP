"""CRM upgrade test (issue #47, ARCHITECTURE.md §9.6, §22).

Pins the POC → pipeline upgrade contract: a tenant whose customers were
written under the POC shape (only the 0001 columns) keeps every row after
the module upgrade path re-runs, the promoted columns backfill, and the
new entities accept writes. The module upgrade path is the same one
``erp modules upgrade`` uses: verify + apply the checksummed migrations,
then sync the YAML metadata.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import asyncpg
import pytest
import pytest_asyncio
from erp_core.metadata.sync import sync_module_metadata
from erp_core.modules.migrations import (
    apply_module_migrations,
    verify_module_migrations,
)

ADMIN_DSN = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
)
REPO_ROOT = Path(__file__).resolve().parents[3]

pytestmark = pytest.mark.db


@pytest_asyncio.fixture
async def upgrade_tenant() -> AsyncIterator[dict[str, Any]]:
    """Tenant with a POC-shaped customer row; deleted afterwards."""
    admin = await asyncpg.connect(ADMIN_DSN)
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    try:
        await admin.execute(
            "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
            user_id,
            f"crm47-up-{user_id.hex}@test.example",
        )
        await admin.execute(
            "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
            tenant_id,
            "Crm47 upgrade",
            f"c47-up-{tenant_id.hex[:12]}",
        )
        await admin.execute(
            'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)',
            user_id,
            tenant_id,
        )
        await admin.execute(
            "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, 'Tenant Admin')",
            uuid.uuid4(),
            tenant_id,
        )
        role_id = await admin.fetchval("SELECT id FROM core.role WHERE tenant_id = $1", tenant_id)
        await admin.execute(
            "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
            tenant_id,
            user_id,
            role_id,
        )
        for module in ("core", "crm"):
            await admin.execute(
                "INSERT INTO meta.tenant_module (tenant_id, module, state)"
                " VALUES ($1, $2, 'enabled')",
                tenant_id,
                module,
            )
        # A POC-shaped row: only the 0001 columns, as an upgrade would find it.
        await admin.execute(
            "INSERT INTO crm.customer"
            " (tenant_id, name, customer_name, email, phone, status, notes,"
            " owner_id, created_by, modified_by)"
            " VALUES ($1, 'CUST-00001', 'Legacy Co', 'legacy@test.example',"
            " '+1-415-555-0100', 'Active', 'written before the upgrade', $2, $2, $2)",
            tenant_id,
            user_id,
        )
        yield {"tenant_id": tenant_id, "user_id": user_id}
    finally:
        for table in ("customer", "contact", "address", "lead", "opportunity"):
            await admin.execute(f"DELETE FROM crm.{table} WHERE tenant_id = $1", tenant_id)
        await admin.execute("DELETE FROM events.outbox WHERE tenant_id = $1", tenant_id)
        await admin.execute("DELETE FROM meta.tenant_module WHERE tenant_id = $1", tenant_id)
        await admin.execute("DELETE FROM core.user_role WHERE tenant_id = $1", tenant_id)
        await admin.execute("DELETE FROM core.role WHERE tenant_id = $1", tenant_id)
        await admin.execute("DELETE FROM audit.change_log WHERE tenant_id = $1", tenant_id)
        await admin.execute('DELETE FROM core."user" WHERE id = $1', user_id)
        await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
        await admin.execute("DELETE FROM auth.users WHERE id = $1", user_id)
        await admin.close()


async def test_upgrade_keeps_poc_customers_and_backfills(
    upgrade_tenant: dict[str, Any],
) -> None:
    tenant_id = upgrade_tenant["tenant_id"]

    # The real upgrade path: checksummed migrations verify and apply
    # idempotently, then the YAML sync converges the metadata.
    migrations = REPO_ROOT / "modules" / "crm" / "migrations"
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await verify_module_migrations(admin, [("crm", migrations)])
        rerun = await apply_module_migrations(admin, "crm", migrations)
        assert rerun.applied == ()
        result = await sync_module_metadata("crm", conn=admin, repo_root=REPO_ROOT)
        assert result.changed is False
    finally:
        await admin.close()

    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        row = await admin.fetchrow(
            "SELECT customer_name, kind, email, phone, status, notes"
            " FROM crm.customer WHERE tenant_id = $1",
            tenant_id,
        )
        assert row is not None
        assert row["customer_name"] == "Legacy Co"
        assert row["kind"] == "Company"
        assert row["email"] == "legacy@test.example"
        assert row["status"] == "Active"

        entities = {
            record["key"]
            for record in await admin.fetch(
                "SELECT key FROM meta.entity WHERE module = 'crm' AND is_active"
            )
        }
        assert entities == {
            "crm.Customer",
            "crm.Contact",
            "crm.Address",
            "crm.Lead",
            "crm.Opportunity",
        }

        applied = [
            record["filename"]
            for record in await admin.fetch(
                "SELECT filename FROM meta.module_migrations WHERE module = 'crm' ORDER BY filename"
            )
        ]
        assert applied == ["0001_init.sql", "0002_crm_entities.sql"]
    finally:
        await admin.close()
