"""Purchasing install and upgrade tests (issue #49, ARCHITECTURE.md §9.6, §22).

Pins the install contract: ``on_install`` seeds no business data
(suppliers and orders are tenant data, never defaults) but inserts the
default print formats idempotently, and the module upgrade path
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
        await create_identity_user(admin, user_id, f"pur49-install-{user_id.hex}@test.example")
        await admin.execute(
            "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
            tenant_id,
            "Pur49 install",
            f"p49-install-{tenant_id.hex[:12]}",
        )
        await admin.execute(
            'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)',
            user_id,
            tenant_id,
        )
        for module in ("core", "inventory", "printing", "purchasing"):
            await admin.execute(
                "INSERT INTO meta.tenant_module (tenant_id, module, state)"
                " VALUES ($1, $2, 'enabled')",
                tenant_id,
                module,
            )
        yield {"tenant_id": tenant_id, "user_id": user_id}
    finally:
        for table in (
            "purchase_receipt_line",
            "purchase_receipt",
            "purchase_order_line",
            "purchase_order",
            "supplier",
        ):
            await admin.execute(f"DELETE FROM purchasing.{table} WHERE tenant_id = $1", tenant_id)
        await admin.execute("DELETE FROM printing.print_format WHERE tenant_id = $1", tenant_id)
        await admin.execute("DELETE FROM events.outbox WHERE tenant_id = $1", tenant_id)
        await admin.execute("DELETE FROM meta.tenant_module WHERE tenant_id = $1", tenant_id)
        await admin.execute('DELETE FROM core."user" WHERE id = $1', user_id)
        await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
        await delete_identity_user(admin, user_id)
        await admin.close()


@pytest.mark.usefixtures("module_services")
async def test_on_install_seeds_formats_but_no_business_data(
    install_tenant: dict[str, Any],
) -> None:
    from erp_purchasing import module as purchasing_module

    tenant_id = install_tenant["tenant_id"]
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        async with admin.transaction():
            ctx = SimpleNamespace(
                connection=TenantConnection(admin, tenant_id), tenant_id=tenant_id
            )
            first = await purchasing_module.on_install(ctx)
            assert first is None
            await purchasing_module.on_install(ctx)

            suppliers = await admin.fetchval(
                "SELECT COUNT(*) FROM purchasing.supplier WHERE tenant_id = $1", tenant_id
            )
            orders = await admin.fetchval(
                "SELECT COUNT(*) FROM purchasing.purchase_order WHERE tenant_id = $1", tenant_id
            )
            assert int(suppliers) == 0
            assert int(orders) == 0

            formats = await admin.fetch(
                "SELECT title FROM printing.print_format"
                " WHERE tenant_id = $1 AND deleted_at IS NULL ORDER BY title",
                tenant_id,
            )
            assert [row["title"] for row in formats] == [
                "Standard Purchase Order",
                "Standard Purchase Receipt",
            ]

            # Tenant edits survive: disabling keeps the row, re-enabling
            # never duplicates it.
            await admin.execute(
                "UPDATE printing.print_format SET disabled = true"
                " WHERE tenant_id = $1 AND title = 'Standard Purchase Order'",
                tenant_id,
            )
        async with admin.transaction():
            await purchasing_module.on_install(
                SimpleNamespace(connection=TenantConnection(admin, tenant_id), tenant_id=tenant_id)
            )
            rows = await admin.fetch(
                "SELECT title, disabled FROM printing.print_format"
                " WHERE tenant_id = $1 AND deleted_at IS NULL",
                tenant_id,
            )
            assert len(rows) == 2
            edited = next(row for row in rows if row["title"] == "Standard Purchase Order")
            assert edited["disabled"] is True
    finally:
        await admin.close()


async def test_upgrade_reruns_cleanly_with_data(install_tenant: dict[str, Any]) -> None:
    tenant_id = install_tenant["tenant_id"]
    user_id = install_tenant["user_id"]
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await admin.execute(
            "INSERT INTO purchasing.supplier"
            " (tenant_id, name, supplier_name, owner_id)"
            " VALUES ($1, 'SUP-00001', 'Upgrade Co', $2)",
            tenant_id,
            user_id,
        )
        await admin.execute(
            "INSERT INTO purchasing.purchase_order"
            " (tenant_id, name, supplier, order_date, owner_id)"
            " SELECT $1, 'PUR-ORD-00001', id, '2026-01-01', $2"
            " FROM purchasing.supplier WHERE tenant_id = $1",
            tenant_id,
            user_id,
        )

        migrations = REPO_ROOT / "modules" / "purchasing" / "migrations"
        await verify_module_migrations(admin, [("purchasing", migrations)])
        rerun = await apply_module_migrations(admin, "purchasing", migrations)
        assert rerun.applied == ()
        result = await sync_module_metadata("purchasing", conn=admin, repo_root=REPO_ROOT)
        assert result.changed is False
    finally:
        await admin.close()

    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        row = await admin.fetchrow(
            "SELECT supplier_name FROM purchasing.supplier WHERE tenant_id = $1",
            tenant_id,
        )
        assert row is not None
        assert row["supplier_name"] == "Upgrade Co"
        order = await admin.fetchrow(
            "SELECT status FROM purchasing.purchase_order WHERE tenant_id = $1",
            tenant_id,
        )
        assert order is not None
        assert order["status"] == "Draft"
    finally:
        await admin.close()


async def test_missing_printing_tables_do_not_abort_the_enable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Printing is in the build but not in the database (issue #418)."""
    from erp_purchasing import fixtures

    class _NotInstalled:
        async def ensure_defaults(self, connection: Any, **_: Any) -> list[str]:
            await connection.fetch("SELECT 1 FROM printing.t418_missing")
            return []

    services = SimpleNamespace(optional=lambda _name: _NotInstalled())
    monkeypatch.setattr(fixtures, "get_service_registry", lambda: services)
    connection = await asyncpg.connect(ADMIN_DSN)
    try:
        async with connection.transaction():
            assert await fixtures.ensure_default_formats(connection, tenant_id=uuid.uuid4()) == []
            assert await connection.fetchval("SELECT 1") == 1
    finally:
        await connection.close()
