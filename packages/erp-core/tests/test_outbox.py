"""Tests for erp_core.outbox and EngineTransaction.emit (ARCHITECTURE.md §13.1, §13.2).

Integration tests run against the shared local database (no resets): every
test seeds its own tenant/users under unique ids and deletes them
afterwards, mirroring packages/erp-core/tests/test_db.py.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from erp_core.data import TenantConnection
from erp_core.db import EngineTransaction, close_pool, engine_transaction_for, get_pool
from erp_core.outbox import (
    emit_event,
    event_type,
    is_standard_event_type,
    workflow_event_type,
)
from erp_core.testing import create_identity_user, delete_identity_user

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")

pytestmark = pytest.mark.db


def test_event_type_builds_dotted_name() -> None:
    assert event_type("sales.SalesOrder", "created") == "sales.SalesOrder.created"
    assert event_type("sales.SalesOrder", "submitted") == "sales.SalesOrder.submitted"
    assert event_type("sales.SalesOrder", "deleted") == "sales.SalesOrder.deleted"


def test_event_type_rejects_blank_inputs() -> None:
    with pytest.raises(ValueError, match="entity_key"):
        event_type("", "created")
    with pytest.raises(ValueError, match="kind"):
        event_type("sales.SalesOrder", "")


def test_workflow_event_type_names_state() -> None:
    assert (
        workflow_event_type("sales.SalesOrder", "Approved") == "sales.SalesOrder.workflow.Approved"
    )
    with pytest.raises(ValueError, match="state"):
        workflow_event_type("sales.SalesOrder", "")
    with pytest.raises(ValueError, match="entity_key"):
        workflow_event_type("", "Approved")


def test_is_standard_event_type_separates_custom_events() -> None:
    for kind in ("created", "updated", "submitted", "cancelled", "deleted"):
        assert is_standard_event_type(f"sales.SalesOrder.{kind}")
    assert is_standard_event_type("sales.SalesOrder.workflow.Approved")
    assert not is_standard_event_type("inventory.stock.below_reorder")
    assert not is_standard_event_type("acme.loyalty.points_awarded")


@pytest_asyncio.fixture
async def admin() -> AsyncIterator[asyncpg.Connection]:
    connection = await asyncpg.connect(ADMIN_DSN)
    try:
        yield connection
    finally:
        await connection.close()


@pytest_asyncio.fixture
async def _pool_teardown() -> AsyncIterator[None]:
    yield
    await close_pool()


async def _make_member(admin: asyncpg.Connection) -> tuple[UUID, UUID]:
    """Seed one tenant with one member user; return (tenant_id, user_id)."""
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    role_id = uuid.uuid4()
    await create_identity_user(admin, user_id, f"outbox-{user_id.hex}@test.example")
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Outbox {tenant_id.hex[:8]}",
        f"ob-{tenant_id.hex[:12]}",
    )
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)',
        user_id,
        tenant_id,
    )
    await admin.execute(
        "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, 'Tenant Admin')",
        role_id,
        tenant_id,
    )
    await admin.execute(
        "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
        tenant_id,
        user_id,
        role_id,
    )
    return tenant_id, user_id


async def _cleanup_member(admin: asyncpg.Connection, tenant_id: UUID, user_id: UUID) -> None:
    await admin.execute("DELETE FROM events.outbox WHERE tenant_id = $1", tenant_id)
    await admin.execute("DELETE FROM core.user_role WHERE tenant_id = $1", tenant_id)
    await admin.execute("DELETE FROM core.role WHERE tenant_id = $1", tenant_id)
    await admin.execute('DELETE FROM core."user" WHERE id = $1', user_id)
    await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
    await delete_identity_user(admin, user_id)


async def test_emit_event_inserts_row_inside_transaction(
    admin: asyncpg.Connection, _pool_teardown: None
) -> None:
    tenant_id, user_id = await _make_member(admin)
    try:
        async with engine_transaction_for(user_id=str(user_id), tenant_id=str(tenant_id)) as tx:
            document_id = uuid.uuid4()
            event_id = await tx.emit(
                event_type("test.Widget", "created"),
                {"name": "C-1"},
                entity_key="test.Widget",
                document_id=document_id,
            )
            assert isinstance(event_id, UUID)
            row = await tx.connection.fetchrow(
                "SELECT tenant_id, event_type, entity_key, document_id, payload,"
                " dispatched_at FROM events.outbox WHERE id = $1 AND tenant_id = $2",
                event_id,
                tenant_id,
            )
            assert row is not None
            assert row["tenant_id"] == tenant_id
            assert row["event_type"] == "test.Widget.created"
            assert row["entity_key"] == "test.Widget"
            assert row["document_id"] == document_id
            assert row["payload"] == '{"name": "C-1"}'
            assert row["dispatched_at"] is None

        persisted = await admin.fetchval(
            "SELECT count(*) FROM events.outbox WHERE id = $1", event_id
        )
        assert persisted == 1
    finally:
        await _cleanup_member(admin, tenant_id, user_id)


async def test_emit_event_defaults_payload_and_custom_event_shape(
    admin: asyncpg.Connection, _pool_teardown: None
) -> None:
    tenant_id, user_id = await _make_member(admin)
    try:
        async with engine_transaction_for(user_id=str(user_id), tenant_id=str(tenant_id)) as tx:
            event_id = await tx.emit("inventory.stock.below_reorder")
            row = await tx.connection.fetchrow(
                "SELECT event_type, entity_key, document_id, payload"
                " FROM events.outbox WHERE id = $1 AND tenant_id = $2",
                event_id,
                tenant_id,
            )
            assert row is not None
            assert row["event_type"] == "inventory.stock.below_reorder"
            assert row["entity_key"] is None
            assert row["document_id"] is None
            assert row["payload"] == "{}"
    finally:
        await _cleanup_member(admin, tenant_id, user_id)


async def test_emit_event_rejects_blank_type(
    admin: asyncpg.Connection, _pool_teardown: None
) -> None:
    tenant_id, user_id = await _make_member(admin)
    try:
        async with engine_transaction_for(user_id=str(user_id), tenant_id=str(tenant_id)) as tx:
            with pytest.raises(ValueError, match="event_type"):
                await emit_event(tx.connection, tenant_id=tenant_id, event_type="")
    finally:
        await _cleanup_member(admin, tenant_id, user_id)


async def test_rollback_discards_emitted_event(
    admin: asyncpg.Connection, _pool_teardown: None
) -> None:
    tenant_id, user_id = await _make_member(admin)
    try:
        with pytest.raises(RuntimeError, match="boom"):
            async with engine_transaction_for(user_id=str(user_id), tenant_id=str(tenant_id)) as tx:
                await tx.emit(
                    event_type("test.Widget", "created"),
                    entity_key="test.Widget",
                )
                raise RuntimeError("boom")

        assert (
            await admin.fetchval(
                "SELECT count(*) FROM events.outbox WHERE tenant_id = $1", tenant_id
            )
            == 0
        )
    finally:
        await _cleanup_member(admin, tenant_id, user_id)


async def test_emit_reads_tenant_from_connection_context(
    admin: asyncpg.Connection, _pool_teardown: None
) -> None:
    """A directly built EngineTransaction takes its tenant from a TenantConnection."""
    tenant_id, user_id = await _make_member(admin)
    try:
        pool = await get_pool()
        async with pool.acquire() as connection, connection.transaction():
            await connection.execute("SELECT set_config('app.user_id', $1, true)", str(user_id))
            tx = EngineTransaction(TenantConnection(connection, tenant_id))
            event_id = await tx.emit(event_type("test.Widget", "updated"))
            assert isinstance(event_id, UUID)
        assert (
            await admin.fetchval(
                "SELECT count(*) FROM events.outbox WHERE id = $1 AND tenant_id = $2",
                event_id,
                tenant_id,
            )
            == 1
        )
    finally:
        await _cleanup_member(admin, tenant_id, user_id)
