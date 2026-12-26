"""Printing's document-shaped tables keep the kernel's document rules (issue #358).

``printing.print_batch``, ``printing.print_format_version`` and
``printing.print_log`` are no entities, so the catalog gives them no rules.
The platform triggers used to give them the draft-only delete and the
version bump; Printing now asks for both through
``sdk.register_document_rules`` where it declares the tables. Each test
runs in one rolled-back transaction.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator

import asyncpg
import pytest
import pytest_asyncio
from erp_core import errors, sdk
from erp_printing.batches import PRINT_BATCH
from erp_printing.service import PRINT_FORMAT_VERSION, PRINT_LOG

pytestmark = pytest.mark.db

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")


@pytest_asyncio.fixture
async def conn() -> AsyncIterator[sdk.TenantConnection]:
    connection = await asyncpg.connect(ADMIN_DSN)
    transaction = connection.transaction()
    await transaction.start()
    try:
        yield sdk.TenantConnection(connection, uuid.uuid4())
    finally:
        await transaction.rollback()
        await connection.close()


def test_the_three_tables_ask_for_the_rules() -> None:
    for table in (PRINT_BATCH, PRINT_FORMAT_VERSION, PRINT_LOG):
        assert sdk.write_hooks.has_hooks(table.name), table.name


async def test_a_content_change_moves_the_batch_version(conn: sdk.TenantConnection) -> None:
    batch = await sdk.insert(
        conn, PRINT_BATCH, {"name": "B-358", "entity_key": "x.Doc", "document_ids": []}
    )
    changed = await sdk.update(conn, PRINT_BATCH, batch["id"], {"error": "expired"})
    assert changed is not None
    assert changed["version"] == batch["version"] + 1
    same = await sdk.update(conn, PRINT_BATCH, batch["id"], {"error": "expired"})
    assert same is not None
    assert same["version"] == changed["version"]


async def test_only_draft_log_rows_are_deleted(conn: sdk.TenantConnection) -> None:
    values = {
        "name": "L-358",
        "entity_key": "x.Doc",
        "document_id": uuid.uuid4(),
        "output_kind": "pdf",
        "format_version": 1,
    }
    draft = await sdk.insert(conn, PRINT_LOG, values)
    assert await sdk.delete(conn, PRINT_LOG, draft["id"]) is not None
    kept = await sdk.insert(conn, PRINT_LOG, {**values, "name": "L-358-2"})
    await conn.execute(
        "UPDATE printing.print_log SET docstatus = 1 WHERE tenant_id = $1 AND id = $2",
        conn.tenant_id,
        kept["id"],
    )
    with pytest.raises(errors.ValidationError, match="rejected by the database"):
        await sdk.delete(conn, PRINT_LOG, kept["id"])
