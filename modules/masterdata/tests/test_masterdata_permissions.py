"""Master data permission defaults sync test (issue #45).

Verifies ``erp modules install``/``sync_module_metadata`` loads the
permissions shipped in ``modules/masterdata/metadata/permissions.yaml``.
This test is about the masterdata module itself, so it lives with the
module — the platform suites must not require ``masterdata``.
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

ENTITIES = [
    "masterdata.Currency",
    "masterdata.CurrencyRate",
    "masterdata.Uom",
    "masterdata.UomConversion",
    "masterdata.Country",
]

ADMINS = ("Tenant Admin", "Administrator", "System Manager")


async def test_sync_loads_masterdata_permission_defaults() -> None:
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        result = await sync_module_metadata("masterdata", conn=admin, repo_root=REPO_ROOT)
        assert result.changed is False
        for entity in ENTITIES:
            rows = await admin.fetch(
                "SELECT role, permlevel, can_read, can_write, can_create,"
                " can_delete, can_export, can_print"
                " FROM meta.permission WHERE entity_key = $1 AND is_active",
                entity,
            )
            by_role = {row["role"]: dict(row) for row in rows}
            assert set(by_role) >= {*ADMINS, "All"}
            for admin_role in ADMINS:
                assert by_role[admin_role]["permlevel"] == 0
                assert all(
                    by_role[admin_role][column]
                    for column in (
                        "can_read",
                        "can_write",
                        "can_create",
                        "can_delete",
                        "can_export",
                        "can_print",
                    )
                )
            assert by_role["All"]["can_read"] is True
            assert by_role["All"]["can_write"] is False
            assert by_role["All"]["can_create"] is False
            assert by_role["All"]["can_delete"] is False
    finally:
        await admin.close()
