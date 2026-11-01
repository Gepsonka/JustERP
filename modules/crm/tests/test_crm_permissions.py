"""CRM permission defaults sync test (issues #177, #47).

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

ENTITIES = (
    "crm.Customer",
    "crm.Contact",
    "crm.Address",
    "crm.Lead",
    "crm.Opportunity",
)


async def test_sync_loads_module_permission_defaults() -> None:
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        result = await sync_module_metadata("crm", conn=admin, repo_root=REPO_ROOT)
        assert result.changed is False
        for entity in ENTITIES:
            rows = await admin.fetch(
                "SELECT role, permlevel, if_owner, can_read, can_write, can_create,"
                " can_delete, can_export, can_print"
                " FROM meta.permission WHERE entity_key = $1 AND is_active",
                entity,
            )
            by_role: dict[str, list[dict[str, object]]] = {}
            for row in rows:
                by_role.setdefault(row["role"], []).append(dict(row))
            assert set(by_role) >= {"Tenant Admin", "Sales User", "Sales Manager"}, entity

            admin_rows = by_role["Tenant Admin"]
            assert len(admin_rows) == 1, entity
            assert admin_rows[0]["permlevel"] == 0, entity
            assert all(
                admin_rows[0][column]
                for column in (
                    "can_read",
                    "can_write",
                    "can_create",
                    "can_delete",
                    "can_export",
                    "can_print",
                )
            ), entity

            # Sales User reads everything and creates, but writes only
            # rows they own (one `if_owner` row carries the write grant).
            seller_rows = by_role["Sales User"]
            assert any(row["can_read"] and not row["if_owner"] for row in seller_rows), entity
            assert any(row["can_create"] for row in seller_rows), entity
            owner_writes = [row for row in seller_rows if row["if_owner"]]
            assert len(owner_writes) == 1, entity
            assert owner_writes[0]["can_write"] is True, entity
            assert not any(row["can_delete"] for row in seller_rows), entity

            manager_rows = by_role["Sales Manager"]
            assert len(manager_rows) == 1, entity
            assert manager_rows[0]["if_owner"] is False, entity
            assert manager_rows[0]["can_delete"] is True, entity
            assert manager_rows[0]["can_export"] is True, entity
            assert manager_rows[0]["can_print"] is True, entity
    finally:
        await admin.close()
