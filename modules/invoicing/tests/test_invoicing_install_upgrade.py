"""Invoicing install and upgrade contract (issue #60, ARCHITECTURE.md §9.6).

The module ships no tenant seed data, so install is the migration plus
the YAML sync. Both must be idempotent: a second run applies nothing,
verifies the checksum, and reports no metadata change while the
entities, views, permissions and the settings singleton stay active.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from erp_core.metadata.sync import sync_module_metadata
from erp_core.modules.migrations import apply_module_migrations, verify_module_migrations
from invoicing_helpers import connect_admin

REPO_ROOT = Path(__file__).resolve().parents[3]

pytestmark = pytest.mark.db


async def test_invoicing_install_and_resync_are_idempotent() -> None:
    admin = await connect_admin()
    try:
        migrations = REPO_ROOT / "modules" / "invoicing" / "migrations"
        await verify_module_migrations(admin, [("invoicing", migrations)])
        rerun = await apply_module_migrations(admin, "invoicing", migrations)
        assert rerun.applied == ()
        first = await sync_module_metadata("invoicing", conn=admin, repo_root=REPO_ROOT)
        second = await sync_module_metadata("invoicing", conn=admin, repo_root=REPO_ROOT)
        assert second.changed is False
        assert first.version == second.version

        entities = {
            row["key"]: row
            for row in await admin.fetch(
                "SELECT key, is_child, is_singleton FROM meta.entity"
                " WHERE module = 'invoicing' AND is_active"
            )
        }
        assert set(entities) == {
            "invoicing.SalesInvoice",
            "invoicing.SalesInvoiceLine",
            "invoicing.PurchaseInvoice",
            "invoicing.PurchaseInvoiceLine",
            "invoicing.PurchaseInvoiceTax",
            "invoicing.SalesInvoiceTax",
            "invoicing.InvoiceSettings",
        }
        assert entities["invoicing.SalesInvoiceLine"]["is_child"] is True
        assert entities["invoicing.PurchaseInvoiceLine"]["is_child"] is True
        assert entities["invoicing.SalesInvoiceTax"]["is_child"] is True
        assert entities["invoicing.PurchaseInvoiceTax"]["is_child"] is True
        assert entities["invoicing.InvoiceSettings"]["is_singleton"] is True

        views = {
            row["key"]
            for row in await admin.fetch(
                "SELECT key FROM meta.view WHERE module = 'invoicing' AND is_active"
            )
        }
        assert views == {
            "invoicing.SalesInvoice.form",
            "invoicing.SalesInvoice.list",
            "invoicing.PurchaseInvoice.form",
            "invoicing.PurchaseInvoice.list",
            "invoicing.InvoiceSettings.form",
        }

        grants = {
            (row["entity_key"], row["role"])
            for row in await admin.fetch(
                "SELECT entity_key, role FROM meta.permission"
                " WHERE entity_key LIKE 'invoicing.%' AND is_active"
            )
        }
        for entity in entities:
            assert (entity, "Tenant Admin") in grants
        assert ("invoicing.SalesInvoice", "Invoicing Manager") in grants
        assert ("invoicing.SalesInvoice", "Invoicing User") in grants

        files = [
            row["filename"]
            for row in await admin.fetch(
                "SELECT filename FROM meta.module_migrations WHERE module = 'invoicing'"
                " ORDER BY filename"
            )
        ]
        assert files == [
            "0001_init.sql",
            "0002_line_discount.sql",
            "0003_applied_tax_rate.sql",
            "0004_line_reverse_charge.sql",
            "0005_document_details.sql",
            "0006_retention_years.sql",
        ]
    finally:
        await admin.close()
