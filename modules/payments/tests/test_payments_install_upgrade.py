"""Payments install and upgrade contract (issue #61, ARCHITECTURE.md §9.6)."""

from __future__ import annotations

from pathlib import Path

import pytest
from erp_core.metadata.sync import sync_module_metadata
from erp_core.modules.migrations import apply_module_migrations, verify_module_migrations
from payments_helpers import connect_admin

REPO_ROOT = Path(__file__).resolve().parents[3]

pytestmark = pytest.mark.db


async def test_payments_install_and_resync_are_idempotent() -> None:
    admin = await connect_admin()
    try:
        migrations = REPO_ROOT / "modules" / "payments" / "migrations"
        await verify_module_migrations(admin, [("payments", migrations)])
        rerun = await apply_module_migrations(admin, "payments", migrations)
        assert rerun.applied == ()
        first = await sync_module_metadata("payments", conn=admin, repo_root=REPO_ROOT)
        second = await sync_module_metadata("payments", conn=admin, repo_root=REPO_ROOT)
        assert second.changed is False
        assert first.version == second.version

        entities = {
            row["key"]: row
            for row in await admin.fetch(
                "SELECT key, is_child, is_singleton FROM meta.entity"
                " WHERE module = 'payments' AND is_active"
            )
        }
        assert set(entities) == {
            "payments.PaymentEntry",
            "payments.PaymentAllocation",
            "payments.PaymentSettings",
            "payments.BankAccount",
            "payments.BankStatement",
            "payments.BankStatementLine",
        }
        assert entities["payments.PaymentAllocation"]["is_child"] is True
        assert entities["payments.PaymentSettings"]["is_singleton"] is True

        views = {
            row["key"]
            for row in await admin.fetch(
                "SELECT key FROM meta.view WHERE module = 'payments' AND is_active"
            )
        }
        assert "payments.PaymentEntry.form" in views
        assert "payments.BankStatementLine.list" in views

        grants = {
            (row["entity_key"], row["role"])
            for row in await admin.fetch(
                "SELECT entity_key, role FROM meta.permission"
                " WHERE entity_key LIKE 'payments.%' AND is_active"
            )
        }
        assert ("payments.PaymentEntry", "Payments Manager") in grants
        assert ("payments.PaymentEntry", "Payments User") in grants
        assert ("payments.BankStatementLine", "Bank Reconciliation") in grants

        files = [
            row["filename"]
            for row in await admin.fetch(
                "SELECT filename FROM meta.module_migrations WHERE module = 'payments'"
                " ORDER BY filename"
            )
        ]
        assert files == [
            "0001_init.sql",
            "0002_payment_statement_line.sql",
            "0003_invoice_bank_account.sql",
            "0004_statement_line_fingerprint.sql",
        ]
    finally:
        await admin.close()
