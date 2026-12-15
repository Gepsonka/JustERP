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
            "0002_payment_tracking.sql",
            "0003_tax_lines.sql",
            "0004_tax_backfill.sql",
            "0005_invoice_settings_base_choice.sql",
        ]
    finally:
        await admin.close()


async def test_tax_backfill_adds_a_legacy_row_to_submitted_invoices(
    invoicing_tenants: dict,
) -> None:
    """The migration runner applies 0004 idempotently to real, non-empty data."""
    tenant = invoicing_tenants
    admin = await connect_admin()
    try:
        invoice_id = await admin.fetchval(
            "INSERT INTO invoicing.sales_invoice"
            " (tenant_id, name, customer, posting_date, docstatus, subtotal,"
            "  tax_total, grand_total, owner_id, created_by, modified_by)"
            " VALUES ($1, 'SINV-LEGACY-BACKFILL', 'ACME', '2026-02-10', 1,"
            "  100.00, 27.00, 127.00, $2, $2, $2) RETURNING id",
            tenant["tenant_id"],
            tenant["users"]["admin"]["user_id"],
        )
        migrations = REPO_ROOT / "modules" / "invoicing" / "migrations"
        await admin.execute(
            "DELETE FROM meta.module_migrations"
            " WHERE module = 'invoicing' AND filename = '0004_tax_backfill.sql'"
        )
        applied = await apply_module_migrations(admin, "invoicing", migrations)
        assert "0004_tax_backfill.sql" in applied.applied
        rows = await admin.fetch(
            "SELECT tax_code, taxable_base, tax_amount, exemption_reason"
            " FROM invoicing.sales_invoice_tax"
            " WHERE tenant_id = $1 AND parent_id = $2",
            tenant["tenant_id"],
            invoice_id,
        )
        assert len(rows) == 1
        assert rows[0]["tax_code"] == "legacy"
        assert str(rows[0]["taxable_base"]) == "100.00"
        assert str(rows[0]["tax_amount"]) == "27.00"
        assert "pre-0003" in str(rows[0]["exemption_reason"])

        rerun = await apply_module_migrations(admin, "invoicing", migrations)
        assert rerun.applied == ()
        count = await admin.fetchval(
            "SELECT count(*) FROM invoicing.sales_invoice_tax"
            " WHERE tenant_id = $1 AND parent_id = $2",
            tenant["tenant_id"],
            invoice_id,
        )
        assert count == 1
    finally:
        await admin.close()
