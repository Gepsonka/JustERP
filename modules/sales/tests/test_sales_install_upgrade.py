"""Sales install and upgrade tests (issue #48, ARCHITECTURE.md §9.6, §22).

Pins the install contract: ``on_install`` seeds the default print
formats once per tenant where printing is enabled (idempotent, keeps
tenant edits, silent elsewhere), and the module upgrade path
(checksummed migrations plus YAML sync) re-runs cleanly after data
exists.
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
from erp_core.data import TenantConnection
from erp_core.metadata.sync import sync_module_metadata
from erp_core.modules.migrations import apply_module_migrations, verify_module_migrations
from erp_core.sdk import build_engine_registries
from erp_core.services import get_service_registry, set_service_registry
from erp_core.testing import create_identity_user, delete_identity_user

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")
REPO_ROOT = Path(__file__).resolve().parents[3]

pytestmark = pytest.mark.db


@pytest_asyncio.fixture
async def module_services() -> AsyncIterator[None]:
    """The installed modules' services (``printing.formats``), registered as at startup."""
    previous = get_service_registry()
    await build_engine_registries()
    try:
        yield
    finally:
        set_service_registry(previous)


@pytest_asyncio.fixture
async def install_tenant() -> AsyncIterator[dict[str, Any]]:
    """Tenant with the module enabled but ``on_install`` not yet run."""
    admin = await asyncpg.connect(ADMIN_DSN)
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    try:
        await create_identity_user(admin, user_id, f"sales-install-{user_id.hex}@test.example")
        await admin.execute(
            "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
            tenant_id,
            "Sales install",
            f"sales-install-{tenant_id.hex[:12]}",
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
            " VALUES ($1, 'sales', 'enabled')",
            tenant_id,
        )
        yield {"tenant_id": tenant_id, "user_id": user_id}
    finally:
        for table in (
            "quotation_line",
            "quotation",
            "sales_order_line",
            "sales_order",
            "delivery_note_line",
            "delivery_note",
            "item_price",
        ):
            await admin.execute(f"DELETE FROM sales.{table} WHERE tenant_id = $1", tenant_id)
        await admin.execute("DELETE FROM crm.customer WHERE tenant_id = $1", tenant_id)
        await admin.execute("DELETE FROM events.outbox WHERE tenant_id = $1", tenant_id)
        await admin.execute("DELETE FROM meta.tenant_module WHERE tenant_id = $1", tenant_id)
        await admin.execute('DELETE FROM core."user" WHERE id = $1', user_id)
        await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
        await delete_identity_user(admin, user_id)
        await admin.close()


@pytest.mark.usefixtures("module_services")
async def test_on_install_seeds_formats_idempotently_where_printing_is_enabled(
    install_tenant: dict[str, Any],
) -> None:
    """Print formats seed once where printing is enabled, never elsewhere."""
    from erp_sales import module as sales_module

    tenant_id = install_tenant["tenant_id"]
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        # No printing: silent, nothing inserted.
        async with admin.transaction():
            ctx = SimpleNamespace(
                connection=TenantConnection(admin, tenant_id), tenant_id=tenant_id
            )
            await sales_module.on_install(ctx)
            count = await admin.fetchval(
                "SELECT COUNT(*) FROM printing.print_format WHERE tenant_id = $1", tenant_id
            )
            assert count == 0

        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state)"
            " VALUES ($1, 'printing', 'enabled')",
            tenant_id,
        )
        async with admin.transaction():
            ctx = SimpleNamespace(
                connection=TenantConnection(admin, tenant_id), tenant_id=tenant_id
            )
            await sales_module.on_install(ctx)
            await sales_module.on_install(ctx)
            await sales_module.on_upgrade(ctx, "0.1.0")

            titles = {
                row["title"]
                for row in await admin.fetch(
                    "SELECT title FROM printing.print_format WHERE tenant_id = $1", tenant_id
                )
            }
            assert titles == {
                "Standard Quotation",
                "Standard Sales Order",
                "Standard Delivery Note",
            }
    finally:
        await admin.execute(
            "DELETE FROM printing.print_format WHERE tenant_id = $1", install_tenant["tenant_id"]
        )
        await admin.execute(
            "DELETE FROM meta.tenant_module WHERE tenant_id = $1 AND module = 'printing'",
            install_tenant["tenant_id"],
        )
        await admin.close()


async def test_upgrade_reruns_cleanly_with_data(install_tenant: dict[str, Any]) -> None:
    """Checksummed migrations plus YAML sync re-run cleanly after data exists."""
    tenant_id = install_tenant["tenant_id"]
    user_id = install_tenant["user_id"]
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        customer = await admin.fetchval(
            "INSERT INTO crm.customer (tenant_id, name, customer_name, owner_id)"
            " VALUES ($1, 'CUST-00001', 'Upgrade Co', $2) RETURNING id",
            tenant_id,
            user_id,
        )
        await admin.execute(
            "INSERT INTO sales.quotation (tenant_id, name, customer, valid_until, owner_id)"
            " VALUES ($1, 'SAL-QTN-00001', $3, '2027-01-01', $2)",
            tenant_id,
            user_id,
            customer,
        )

        migrations = REPO_ROOT / "modules" / "sales" / "migrations"
        await verify_module_migrations(admin, [("sales", migrations)])
        rerun = await apply_module_migrations(admin, "sales", migrations)
        assert rerun.applied == ()
        result = await sync_module_metadata("sales", conn=admin, repo_root=REPO_ROOT)
        assert result.changed is False
    finally:
        await admin.close()

    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        row = await admin.fetchrow(
            "SELECT valid_until, status FROM sales.quotation WHERE tenant_id = $1",
            tenant_id,
        )
        assert row is not None
        assert str(row["valid_until"]) == "2027-01-01"
        assert row["status"] == "Draft"

        entities = {
            record["key"]
            for record in await admin.fetch(
                "SELECT key FROM meta.entity WHERE module = 'sales' AND is_active"
            )
        }
        assert entities == {
            "sales.Quotation",
            "sales.QuotationLine",
            "sales.SalesOrder",
            "sales.SalesOrderLine",
            "sales.DeliveryNote",
            "sales.DeliveryNoteLine",
            "sales.ItemPrice",
        }

        applied = [
            record["filename"]
            for record in await admin.fetch(
                "SELECT filename FROM meta.module_migrations"
                " WHERE module = 'sales' ORDER BY filename"
            )
        ]
        assert applied == ["0001_init.sql"]
    finally:
        await admin.close()
