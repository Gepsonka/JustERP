"""Inventory install and upgrade tests (issue #50, ARCHITECTURE.md §9.6, §22).

Pins the install contract: ``on_install`` seeds the default ``Main``
warehouse once per tenant (idempotent, keeps tenant edits), and the
module upgrade path (checksummed migrations plus YAML sync) re-runs
cleanly after data exists.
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
            f"inv50-install-{user_id.hex}@test.example",
        )
        await admin.execute(
            "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
            tenant_id,
            "Inv50 install",
            f"i50-install-{tenant_id.hex[:12]}",
        )
        await admin.execute(
            'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)',
            user_id,
            tenant_id,
        )
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state) VALUES ($1, 'core', 'enabled')",
            tenant_id,
        )
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state)"
            " VALUES ($1, 'inventory', 'enabled')",
            tenant_id,
        )
        yield {"tenant_id": tenant_id, "user_id": user_id}
    finally:
        for table in ("stock_entry_line", "stock_entry", "item", "warehouse"):
            await admin.execute(f"DELETE FROM inventory.{table} WHERE tenant_id = $1", tenant_id)
        await admin.execute("DELETE FROM inventory.reorder_state WHERE tenant_id = $1", tenant_id)
        await admin.execute("DELETE FROM events.outbox WHERE tenant_id = $1", tenant_id)
        await admin.execute("DELETE FROM meta.tenant_module WHERE tenant_id = $1", tenant_id)
        await admin.execute('DELETE FROM core."user" WHERE id = $1', user_id)
        await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
        await admin.execute("DELETE FROM auth.users WHERE id = $1", user_id)
        await admin.close()


async def test_on_install_seeds_main_warehouse_idempotently(
    install_tenant: dict[str, Any],
) -> None:
    from erp_inventory import module as inventory_module

    tenant_id = install_tenant["tenant_id"]
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        async with admin.transaction():
            await admin.execute(
                "SELECT set_config('app.tenant_id', $1, true)", str(tenant_id)
            )
            ctx = SimpleNamespace(connection=admin, tenant_id=tenant_id)
            await inventory_module.on_install(ctx)
            await inventory_module.on_install(ctx)

            rows = await admin.fetch(
                "SELECT name, warehouse_name FROM inventory.warehouse WHERE tenant_id = $1",
                tenant_id,
            )
            assert len(rows) == 1
            assert rows[0]["warehouse_name"] == "Main"
            assert rows[0]["name"].startswith("WH-")

            # A tenant rename survives (existing rows are never updated),
            # and the missing `Main` default is reseeded — the same
            # presence-by-business-key contract as masterdata fixtures.
            await admin.execute(
                "UPDATE inventory.warehouse SET warehouse_name = 'Head office'"
                " WHERE tenant_id = $1",
                tenant_id,
            )
        async with admin.transaction():
            await admin.execute(
                "SELECT set_config('app.tenant_id', $1, true)", str(tenant_id)
            )
            await inventory_module.on_install(
                SimpleNamespace(connection=admin, tenant_id=tenant_id)
            )
            names = {
                row["warehouse_name"]
                for row in await admin.fetch(
                    "SELECT warehouse_name FROM inventory.warehouse WHERE tenant_id = $1",
                    tenant_id,
                )
            }
            assert names == {"Head office", "Main"}
    finally:
        await admin.close()


async def test_upgrade_reruns_cleanly_with_data(install_tenant: dict[str, Any]) -> None:
    tenant_id = install_tenant["tenant_id"]
    user_id = install_tenant["user_id"]
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await admin.execute(
            "INSERT INTO inventory.item"
            " (tenant_id, name, item_code, item_name, owner_id) VALUES ($1, 'ITEM-00001', 'UP-1',"
            " 'Upgrade item', $2)",
            tenant_id,
            user_id,
        )
        await admin.execute(
            "INSERT INTO inventory.warehouse"
            " (tenant_id, name, warehouse_name, owner_id) VALUES ($1, 'WH-00001', 'Main', $2)",
            tenant_id,
            user_id,
        )

        migrations = REPO_ROOT / "modules" / "inventory" / "migrations"
        await verify_module_migrations(admin, [("inventory", migrations)])
        rerun = await apply_module_migrations(admin, "inventory", migrations)
        assert rerun.applied == ()
        result = await sync_module_metadata("inventory", conn=admin, repo_root=REPO_ROOT)
        assert result.changed is False
    finally:
        await admin.close()

    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        row = await admin.fetchrow(
            "SELECT item_code, is_stock_item FROM inventory.item WHERE tenant_id = $1",
            tenant_id,
        )
        assert row is not None
        assert row["item_code"] == "UP-1"
        assert row["is_stock_item"] is True

        entities = {
            record["key"]
            for record in await admin.fetch(
                "SELECT key FROM meta.entity WHERE module = 'inventory' AND is_active"
            )
        }
        assert entities == {
            "inventory.Item",
            "inventory.Warehouse",
            "inventory.StockEntry",
            "inventory.StockEntryLine",
            "inventory.StockLedgerEntry",
            "inventory.Bin",
        }

        applied = [
            record["filename"]
            for record in await admin.fetch(
                "SELECT filename FROM meta.module_migrations"
                " WHERE module = 'inventory' ORDER BY filename"
            )
        ]
        assert applied == ["0001_init.sql"]
    finally:
        await admin.close()
