"""CRM permission defaults sync test (issue #177).

Verifies ``erp modules install``/``sync_module_metadata`` loads the
permissions shipped in ``modules/crm/metadata/permissions.yaml``. This
test is about the CRM module itself, so it lives with the module — the
platform suites must not require ``crm``.
"""

from __future__ import annotations

import os
from pathlib import Path

import asyncpg
import pytest
from erp_core.metadata.sync import sync_module_metadata

ADMIN_DSN = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
)
REPO_ROOT = Path(__file__).resolve().parents[3]

pytestmark = pytest.mark.db

CUSTOMER = "crm.Customer"


async def test_sync_loads_module_permission_defaults() -> None:
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        result = await sync_module_metadata("crm", conn=admin, repo_root=REPO_ROOT)
        assert result.changed is False
        rows = await admin.fetch(
            "SELECT role, permlevel, can_read, can_write, can_create,"
            " can_delete, can_export, can_print"
            " FROM meta.permission WHERE entity_key = $1 AND is_active",
            CUSTOMER,
        )
        by_role = {row["role"]: dict(row) for row in rows}
        assert set(by_role) >= {"Tenant Admin", "Sales User", "Sales Manager"}
        assert by_role["Tenant Admin"]["permlevel"] == 0
        assert all(
            by_role["Tenant Admin"][column]
            for column in (
                "can_read",
                "can_write",
                "can_create",
                "can_delete",
                "can_export",
                "can_print",
            )
        )
        assert by_role["Sales User"]["can_read"] is True
        assert by_role["Sales User"]["can_write"] is True
        assert by_role["Sales User"]["can_create"] is True
        assert by_role["Sales User"]["can_delete"] is False
        assert by_role["Sales Manager"]["can_delete"] is True
        assert by_role["Sales Manager"]["can_export"] is True
        assert by_role["Sales Manager"]["can_print"] is True
    finally:
        await admin.close()
