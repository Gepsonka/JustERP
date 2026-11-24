"""Accounting install and upgrade tests (issue #59, ARCHITECTURE.md §9.6, §22).

Pins the install contract: ``on_install`` seeds the default chart of
accounts once per tenant (idempotent, keeps tenant edits and resolves
parents by code), and the module upgrade path (checksummed migrations
plus YAML sync) re-runs cleanly after data exists.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import asyncpg
import pytest
import pytest_asyncio
from erp_core.metadata.sync import sync_module_metadata
from erp_core.modules.migrations import apply_module_migrations, verify_module_migrations

ADMIN_DSN = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
)
REPO_ROOT = Path(__file__).resolve().parents[3]

pytestmark = pytest.mark.db


@pytest_asyncio.fixture
async def install_tenant() -> AsyncIterator[dict[str, Any]]:
    """Tenant with the module enabled but ``on_install`` not yet run."""
    admin = await asyncpg.connect(ADMIN_DSN)
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    try:
        await admin.execute(
            "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
            user_id,
            f"acc59-install-{user_id.hex}@test.example",
        )
        await admin.execute(
            "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
            tenant_id,
            "Acc59 install",
            f"a59-install-{tenant_id.hex[:12]}",
        )
        await admin.execute(
            'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)',
            user_id,
            tenant_id,
        )
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state)"
            " VALUES ($1, 'core', 'enabled')",
            tenant_id,
        )
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state)"
            " VALUES ($1, 'accounting', 'enabled')",
            tenant_id,
        )
        yield {"tenant_id": tenant_id, "user_id": user_id}
    finally:
        # Superuser cleanup with row triggers disabled: posted accounts
        # and child accounts guard their deletes by design.
        async with admin.transaction():
            await admin.execute("SET LOCAL session_replication_role = 'replica'")
            for table in (
                "gl_entry",
                "gl_entry_balance",
                "journal_entry_line",
                "journal_entry",
                "fiscal_period",
                "fiscal_year",
                "account",
            ):
                await admin.execute(
                    f"DELETE FROM accounting.{table} WHERE tenant_id = $1", tenant_id
                )
        await admin.execute("DELETE FROM events.outbox WHERE tenant_id = $1", tenant_id)
        await admin.execute("DELETE FROM core.naming_counter WHERE tenant_id = $1", tenant_id)
        await admin.execute("DELETE FROM meta.tenant_module WHERE tenant_id = $1", tenant_id)
        await admin.execute('DELETE FROM core."user" WHERE id = $1', user_id)
        await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
        await admin.execute("DELETE FROM auth.users WHERE id = $1", user_id)
        await admin.close()


async def test_on_install_seeds_chart_idempotently(
    install_tenant: dict[str, Any],
) -> None:
    from erp_accounting import module as accounting_module

    tenant_id = install_tenant["tenant_id"]
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        async with admin.transaction():
            await admin.execute("SELECT set_config('app.tenant_id', $1, true)", str(tenant_id))
            ctx = SimpleNamespace(connection=admin, tenant_id=tenant_id)
            await accounting_module.on_install(ctx)
            await accounting_module.on_install(ctx)

            rows = await admin.fetch(
                "SELECT account_code, account_name FROM accounting.account"
                " WHERE tenant_id = $1 AND deleted_at IS NULL",
                tenant_id,
            )
            assert len(rows) == 21
            by_code = {row["account_code"]: row["account_name"] for row in rows}
            assert by_code["1100"] == "Cash in Hand"
            assert by_code["3200"] == "Retained Earnings"
            system_flags = {
                row["account_code"]: row["is_system"]
                for row in await admin.fetch(
                    "SELECT account_code, is_system FROM accounting.account"
                    " WHERE tenant_id = $1 AND account_code IN ('1100', '5400')",
                    tenant_id,
                )
            }
            assert system_flags == {"1100": True, "5400": True}

            parent = await admin.fetchval(
                "SELECT p.account_code FROM accounting.account c"
                " JOIN accounting.account p ON p.id = c.parent_account"
                " WHERE c.tenant_id = $1 AND c.account_code = '1100'",
                tenant_id,
            )
            assert parent == "1000"

            # A tenant rename survives (existing rows are never updated).
            await admin.execute(
                "UPDATE accounting.account SET account_name = 'Mine'"
                " WHERE tenant_id = $1 AND account_code = '1100'",
                tenant_id,
            )
        async with admin.transaction():
            await admin.execute("SELECT set_config('app.tenant_id', $1, true)", str(tenant_id))
            await accounting_module.on_install(
                SimpleNamespace(connection=admin, tenant_id=tenant_id)
            )
            names = {
                row["account_code"]: row["account_name"]
                for row in await admin.fetch(
                    "SELECT account_code, account_name FROM accounting.account"
                    " WHERE tenant_id = $1 AND deleted_at IS NULL",
                    tenant_id,
                )
            }
            assert len(names) == 21
            assert names["1100"] == "Mine"
    finally:
        await admin.close()


async def test_upgrade_reruns_cleanly_with_data(install_tenant: dict[str, Any]) -> None:
    tenant_id = install_tenant["tenant_id"]
    user_id = install_tenant["user_id"]
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await admin.execute(
            "INSERT INTO accounting.account"
            " (tenant_id, name, account_code, account_name, root_type, owner_id)"
            " VALUES ($1, 'ACC-00001', 'UP-1', 'Upgrade account', 'Asset', $2)",
            tenant_id,
            user_id,
        )

        migrations = REPO_ROOT / "modules" / "accounting" / "migrations"
        await verify_module_migrations(admin, [("accounting", migrations)])
        rerun = await apply_module_migrations(admin, "accounting", migrations)
        assert rerun.applied == ()
        result = await sync_module_metadata("accounting", conn=admin, repo_root=REPO_ROOT)
        assert result.changed is False
    finally:
        await admin.close()

    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        row = await admin.fetchrow(
            "SELECT account_code, account_type FROM accounting.account WHERE tenant_id = $1",
            tenant_id,
        )
        assert row is not None
        assert row["account_code"] == "UP-1"
        assert row["account_type"] == "none"

        entities = {
            record["key"]
            for record in await admin.fetch(
                "SELECT key FROM meta.entity WHERE module = 'accounting' AND is_active"
            )
        }
        assert entities == {
            "accounting.Account",
            "accounting.AccountBalance",
            "accounting.FiscalPeriod",
            "accounting.FiscalYear",
            "accounting.GLEntry",
            "accounting.JournalEntry",
            "accounting.JournalEntryLine",
        }

        applied = [
            record["filename"]
            for record in await admin.fetch(
                "SELECT filename FROM meta.module_migrations"
                " WHERE module = 'accounting' ORDER BY filename"
            )
        ]
        assert applied == ["0001_init.sql", "0002_system_account_marker.sql"]
    finally:
        await admin.close()
