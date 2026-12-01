"""EntityStore / TableStore tests (issue #303).

Scratch entity ``t99.StoreItem`` stands in for a module entity: tenant +
soft-delete scoping, UUID/Decimal coercion and version locking are proven
through the store against the branch database, never the shared dev DB.
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import AsyncIterator
from decimal import Decimal
from typing import Any
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from erp_core import errors
from erp_core.db import close_pool, engine_transaction_for_job
from erp_core.filters import FilterField
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.store import EntityStore, TableStore

ADMIN_DSN = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
)
ENGINE_DSN = os.environ.get(
    "ENGINE_DATABASE_URL",
    "postgresql://erp_engine:postgres@127.0.0.1:54322/postgres",
)

pytestmark = pytest.mark.db

STORE_KEY = "t99.StoreItem"

_DEFINITION = {
    "entity": "StoreItem",
    "module": "t99",
    "table": "t99.store_item",
    "label": "Store Item",
    "fields": [
        {"name": "title", "type": "data"},
        {"name": "price", "type": "currency"},
        {"name": "active", "type": "check"},
        {"name": "due_on", "type": "date"},
        {"name": "ref", "type": "link", "target": "t99.StoreItem"},
        {"name": "ext_code", "type": "data"},
    ],
}

_ENTITY_SQL = """INSERT INTO meta.entity
  (key, module, table_name, label, is_submittable, definition)
  VALUES ($1, 't99', $2, $3, FALSE, $4::jsonb)"""

_FIELD_SQL = """INSERT INTO meta.field
  (entity_key, fieldname, module, fieldtype, label, storage,
   required, read_only, in_list_view, in_filter)
  VALUES
    ($1, 'title', 't99', 'data', 'Title', 'column',
     FALSE, FALSE, TRUE, TRUE),
    ($1, 'price', 't99', 'currency', 'Price', 'column',
     FALSE, FALSE, TRUE, TRUE),
    ($1, 'active', 't99', 'check', 'Active', 'column',
     FALSE, FALSE, FALSE, TRUE),
    ($1, 'due_on', 't99', 'date', 'Due on', 'column',
     FALSE, FALSE, FALSE, TRUE),
    ($1, 'ref', 't99', 'link', 'Ref', 'column',
     FALSE, FALSE, FALSE, FALSE),
    ($1, 'ext_code', 't99', 'data', 'Ext code', 'custom',
     FALSE, FALSE, FALSE, FALSE)"""


async def _ensure_store(admin: asyncpg.Connection) -> None:
    await admin.execute("CREATE SCHEMA IF NOT EXISTS t99")
    await admin.execute("SELECT core.create_entity_table('t99', 'store_item', false)")
    await admin.execute(
        "ALTER TABLE t99.store_item"
        " ADD COLUMN IF NOT EXISTS title text,"
        " ADD COLUMN IF NOT EXISTS price numeric,"
        " ADD COLUMN IF NOT EXISTS active boolean,"
        " ADD COLUMN IF NOT EXISTS due_on date,"
        " ADD COLUMN IF NOT EXISTS ref uuid"
    )
    await admin.execute(
        _ENTITY_SQL, STORE_KEY, "t99.store_item", "Store Item", json.dumps(_DEFINITION)
    )
    await admin.execute(_FIELD_SQL, STORE_KEY)
    await admin.execute("CREATE SCHEMA IF NOT EXISTS t99")
    await admin.execute(
        """CREATE TABLE IF NOT EXISTS t99.plain_job (
          id uuid PRIMARY KEY DEFAULT core.uuid_v7(),
          tenant_id uuid NOT NULL,
          status text NOT NULL DEFAULT 'queued',
          requested_by uuid,
          created_at timestamptz NOT NULL DEFAULT now(),
          updated_at timestamptz NOT NULL DEFAULT now()
        )"""
    )
    await admin.execute("ALTER TABLE t99.plain_job ENABLE ROW LEVEL SECURITY")
    await admin.execute("ALTER TABLE t99.plain_job FORCE ROW LEVEL SECURITY")
    await admin.execute("DROP POLICY IF EXISTS tenant_isolation ON t99.plain_job")
    await admin.execute(
        "CREATE POLICY tenant_isolation ON t99.plain_job"
        " USING (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)"
        " WITH CHECK (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)"
    )
    await admin.execute("GRANT ALL ON t99.plain_job TO erp_engine")


async def _drop_store(admin: asyncpg.Connection) -> None:
    await admin.execute("DELETE FROM meta.field WHERE entity_key = $1", STORE_KEY)
    await admin.execute("DELETE FROM meta.entity WHERE key = $1", STORE_KEY)
    await admin.execute("DROP TABLE IF EXISTS t99.store_item")
    await admin.execute("DROP TABLE IF EXISTS t99.plain_job")


async def _make_tenant(admin: asyncpg.Connection, tag: str) -> UUID:
    tenant_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Store {tag}",
        f"store-{tag}-{tenant_id.hex[:12]}",
    )
    return tenant_id


async def _drop_tenant(admin: asyncpg.Connection, tenant_id: UUID) -> None:
    await admin.execute("DELETE FROM events.outbox WHERE tenant_id = $1", tenant_id)
    await admin.execute("DELETE FROM audit.change_log WHERE tenant_id = $1", tenant_id)
    await admin.execute("DELETE FROM t99.store_item WHERE tenant_id = $1", tenant_id)
    await admin.execute("DELETE FROM t99.plain_job WHERE tenant_id = $1", tenant_id)
    await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)


@pytest_asyncio.fixture
async def admin() -> AsyncIterator[asyncpg.Connection]:
    connection = await asyncpg.connect(ADMIN_DSN)
    try:
        yield connection
    finally:
        await connection.close()


@pytest_asyncio.fixture
async def engine_pool() -> AsyncIterator[asyncpg.Pool]:
    pool = await asyncpg.create_pool(ENGINE_DSN, min_size=1, max_size=8, statement_cache_size=0)
    try:
        yield pool
    finally:
        await pool.close()


@pytest_asyncio.fixture
async def tenants(
    admin: asyncpg.Connection, engine_pool: asyncpg.Pool
) -> AsyncIterator[tuple[UUID, UUID]]:
    await _ensure_store(admin)
    tenant_a = await _make_tenant(admin, "a")
    tenant_b = await _make_tenant(admin, "b")
    try:
        yield tenant_a, tenant_b
    finally:
        invalidate_all_cached()
        await _drop_tenant(admin, tenant_a)
        await _drop_tenant(admin, tenant_b)
        await _drop_store(admin)
        await close_pool()


async def _store(
    pool: asyncpg.Pool, tenant_id: UUID, *, entity_key: str = STORE_KEY
) -> tuple[EntityStore, Any]:
    """Open a tenant-scoped transaction and bind a store to it.

    Returns ``(store, transaction)``; the caller holds the transaction
    open with ``async with`` so reads and writes share one txn.
    """
    connection = await pool.acquire()
    transaction = connection.transaction()
    await transaction.start()
    await connection.execute("SELECT set_config('app.tenant_id', $1, true)", str(tenant_id))
    store = await EntityStore.for_entity(connection, entity_key, tenant_id=tenant_id)
    return store, _TxGuard(pool, connection, transaction)


class _TxGuard:
    """Release a manually acquired tenant transaction (test helper)."""

    def __init__(self, pool: asyncpg.Pool, connection: Any, transaction: Any) -> None:
        self._pool = pool
        self._connection = connection
        self._transaction = transaction

    async def commit(self) -> None:
        await self._transaction.commit()
        await self._pool.release(self._connection)

    async def rollback(self) -> None:
        await self._transaction.rollback()
        await self._pool.release(self._connection)


async def test_insert_and_tenant_isolation(
    engine_pool: asyncpg.Pool, tenants: tuple[UUID, UUID]
) -> None:
    """Rows written through one tenant's store are invisible to the other."""
    tenant_a, tenant_b = tenants
    store_a, guard_a = await _store(engine_pool, tenant_a)
    row_a = await store_a.insert({"name": "A-001", "title": "alpha", "price": Decimal("10.00")})
    await guard_a.commit()

    store_b, guard_b = await _store(engine_pool, tenant_b)
    row_b = await store_b.insert({"name": "B-001", "title": "beta", "price": Decimal("20.00")})
    await guard_b.commit()

    store_a2, guard_a2 = await _store(engine_pool, tenant_a)
    try:
        assert (await store_a2.find_by_id(UUID(str(row_a["id"])))) is not None
        # Foreign ids read as missing, never as errors that leak existence.
        assert await store_a2.find_by_id(UUID(str(row_b["id"]))) is None
        titles = sorted(row["title"] for row in await store_a2.find_many())
        assert titles == ["alpha"]
    finally:
        await guard_a2.rollback()

    store_b2, guard_b2 = await _store(engine_pool, tenant_b)
    try:
        titles_b = sorted(row["title"] for row in await store_b2.find_many())
        assert titles_b == ["beta"]
    finally:
        await guard_b2.rollback()


async def test_soft_delete_filtering(engine_pool: asyncpg.Pool, tenants: tuple[UUID, UUID]) -> None:
    """Soft-deleted rows vanish from reads unless explicitly included."""
    tenant_a, _ = tenants
    store, guard = await _store(engine_pool, tenant_a)
    try:
        created = await store.insert({"name": "DEL-001", "title": "gone"})
        assert await store.soft_delete(UUID(str(created["id"]))) is True
        assert await store.find_by_id(UUID(str(created["id"]))) is None
        assert await store.find_many() == []
        visible = await store.find_many(include_deleted=True)
        assert len(visible) == 1
        assert visible[0]["id"] == created["id"]
        revived = await store.find_by_id(UUID(str(created["id"])), include_deleted=True)
        assert revived is not None
        assert revived.get("deleted_at") is not None
    finally:
        await guard.commit()


async def test_version_optimistic_locking(
    engine_pool: asyncpg.Pool, tenants: tuple[UUID, UUID]
) -> None:
    """Writes bump ``version``; stale versions conflict, missing rows 404."""
    tenant_a, _ = tenants
    store, guard = await _store(engine_pool, tenant_a)
    try:
        created = await store.insert({"name": "VER-001", "title": "v1"})
        assert int(created["version"]) == 1
        updated = await store.update(UUID(str(created["id"])), {"title": "v2"}, expected_version=1)
        assert int(updated["version"]) == 2
        with pytest.raises(errors.ConflictError) as excinfo:
            await store.update(UUID(str(created["id"])), {"title": "stale"}, expected_version=1)
        assert int(excinfo.value.details["current_version"]) == 2
        untouched = await store.update(UUID(str(created["id"])), {"title": "v3"})
        assert int(untouched["version"]) == 3
        with pytest.raises(errors.NotFound):
            await store.update(uuid.uuid4(), {"title": "nope"})
        with pytest.raises(errors.NotFound):
            await store.soft_delete(uuid.uuid4())
    finally:
        await guard.commit()


async def test_filter_dsl_ordering_and_coercion(
    engine_pool: asyncpg.Pool, tenants: tuple[UUID, UUID]
) -> None:
    """WHERE reuses the filter DSL; UUID/Decimal coerce; order is explicit."""
    tenant_a, _ = tenants
    ref = uuid.uuid4()
    store, guard = await _store(engine_pool, tenant_a)
    try:
        await store.insert(
            {"name": "F-001", "title": "cheap", "price": "5.00", "active": True, "ref": str(ref)}
        )
        await store.insert(
            {"name": "F-002", "title": "pricey", "price": Decimal("50.00"), "active": False}
        )
        await store.insert({"name": "F-003", "title": "mid", "price": 25, "active": True})
        pricey = await store.find_one(
            {"field": "price", "op": ">=", "value": "40"},
            order_by=["-price"],
        )
        assert pricey is not None
        assert pricey["title"] == "pricey"
        assert isinstance(pricey["price"], Decimal)
        by_ref = await store.find_one({"field": "ref", "op": "=", "value": str(ref)})
        assert by_ref is not None
        assert by_ref["title"] == "cheap"
        cheap_first = await store.find_many(
            {"field": "active", "op": "=", "value": True},
            order_by=["price ASC"],
        )
        assert [row["title"] for row in cheap_first] == ["cheap", "mid"]
        between = await store.find_many(
            {"field": "price", "op": "between", "value": [10, 30]},
            order_by=["title DESC"],
        )
        assert [row["title"] for row in between] == ["mid"]
    finally:
        await guard.commit()


async def test_write_coercion_and_custom_fields(
    engine_pool: asyncpg.Pool, tenants: tuple[UUID, UUID]
) -> None:
    """String UUIDs/dates/decimals coerce on write; custom merges on patch."""
    tenant_a, _ = tenants
    store, guard = await _store(engine_pool, tenant_a)
    try:
        created = await store.insert(
            {
                "name": "C-001",
                "title": "coerce",
                "price": "12.50",
                "due_on": "2026-11-02",
                "ext_code": "X1",
            }
        )
        assert created["price"] == Decimal("12.50")
        assert str(created["due_on"])[:10] == "2026-11-02"
        assert created["ext_code"] == "X1"
        patched = await store.update(UUID(str(created["id"])), {"price": "13.00", "ext_code": "X2"})
        assert patched["price"] == Decimal("13.00")
        assert patched["ext_code"] == "X2"
        assert patched["title"] == "coerce"
    finally:
        await guard.commit()


async def test_unknown_fields_are_rejected(
    engine_pool: asyncpg.Pool, tenants: tuple[UUID, UUID]
) -> None:
    """Hand-written column names never reach SQL: unknown fields are 400."""
    tenant_a, _ = tenants
    store, guard = await _store(engine_pool, tenant_a)
    try:
        with pytest.raises(errors.ValidationError):
            await store.insert({"name": "BAD-001", "nope": "x"})
        created = await store.insert({"name": "BAD-002", "title": "ok"})
        with pytest.raises(errors.ValidationError):
            await store.update(UUID(str(created["id"])), {"tenant_id": str(tenant_a)})
    finally:
        await guard.rollback()


async def test_table_store_tenant_isolation(
    engine_pool: asyncpg.Pool, tenants: tuple[UUID, UUID]
) -> None:
    """Plain module tables get the same tenant scoping without hand SQL."""
    tenant_a, tenant_b = tenants
    fields = {
        "id": FilterField(name="id", column="id", fieldtype="uuid"),
        "status": FilterField(name="status", column="status"),
        "requested_by": FilterField(name="requested_by", column="requested_by", fieldtype="uuid"),
        "created_at": FilterField(name="created_at", column="created_at", fieldtype="datetime"),
    }
    async with engine_transaction_for_job(tenant_id=tenant_a, pool=engine_pool) as tx:
        jobs_a = TableStore(tx.connection, "t99.plain_job", tenant_id=tenant_a, fields=fields)
        row_a = await jobs_a.insert({"status": "queued", "requested_by": tenant_a})
        assert row_a["tenant_id"] == tenant_a
    async with engine_transaction_for_job(tenant_id=tenant_b, pool=engine_pool) as tx:
        jobs_b = TableStore(tx.connection, "t99.plain_job", tenant_id=tenant_b, fields=fields)
        row_b = await jobs_b.insert({"status": "running", "requested_by": tenant_b})
        assert row_b["tenant_id"] == tenant_b
    async with engine_transaction_for_job(tenant_id=tenant_a, pool=engine_pool) as tx:
        jobs_a2 = TableStore(tx.connection, "t99.plain_job", tenant_id=tenant_a, fields=fields)
        assert await jobs_a2.find_by_id(UUID(str(row_b["id"]))) is None
        queued = await jobs_a2.find_many(
            {"field": "status", "op": "=", "value": "queued"},
            order_by=["created_at DESC"],
        )
        assert [row["id"] for row in queued] == [row_a["id"]]
        updated = await jobs_a2.update(UUID(str(row_a["id"])), {"status": "running"})
        assert updated is not None
        assert updated["status"] == "running"
