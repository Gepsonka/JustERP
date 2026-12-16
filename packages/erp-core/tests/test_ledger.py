"""Ledger framework tests (issue #46, ``ARCHITECTURE.md`` §20).

The scratch entities ``t99.Flow`` (strict) and ``t99.FlowOpen``
(``allow_negative: true``) stand in for future business ledgers: neutral
movement entries keyed by ``region``/``category`` with numeric ``qty`` and
``amount``. Nothing here is named stock or account — the kernel ships the
mechanism only. Pure unit tests cover metadata validation; database tests
(``@pytest.mark.db``) run the posting service, reversal, rebuild and
trigger guards against the branch database with per-test tenants.
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import uuid
from collections.abc import AsyncIterator
from decimal import Decimal
from typing import Any
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from erp_core import errors
from erp_core.data import TenantConnection
from erp_core.db import close_pool, engine_transaction_for_job
from erp_core.ledger import (
    LedgerEntry,
    post_entries,
    rebuild_balances,
    reverse_entries,
)
from erp_core.metadata.compiler import (
    MetadataCompileError,
    get_compiled_entity,
    invalidate_all_cached,
)

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")
ENGINE_DSN = os.environ.get(
    "ENGINE_DATABASE_URL",
    "postgresql://erp_engine:postgres@127.0.0.1:55433/justerp",
)

pytestmark = pytest.mark.db

FLOW = "t99.Flow"
FLOW_OPEN = "t99.FlowOpen"

_DEFINITION = {
    "entity": "Flow",
    "module": "t99",
    "table": "t99.flow",
    "label": "Flow",
    "fields": [
        {"name": "region", "type": "data"},
        {"name": "category", "type": "data"},
        {"name": "qty", "type": "quantity"},
        {"name": "amount", "type": "decimal"},
    ],
}


def _ledger_definition(*, allow_negative: bool) -> str:
    definition: dict[str, Any] = dict(_DEFINITION)
    definition["ledger"] = {
        "dimensions": ["region", "category"],
        "amounts": ["qty", "amount"],
        "allow_negative": allow_negative,
    }
    return json.dumps(definition)


_ENTITY_SQL = """INSERT INTO meta.entity
  (key, module, table_name, label, is_submittable, definition)
  VALUES ($1, 't99', $2, $3, FALSE, $4::jsonb)"""

_FIELD_SQL = """INSERT INTO meta.field
  (entity_key, fieldname, module, fieldtype, label, storage,
   required, read_only, in_list_view, in_filter)
  VALUES
    ($1, 'region', 't99', 'data', 'Region', 'column',
     TRUE, FALSE, TRUE, TRUE),
    ($1, 'category', 't99', 'data', 'Category', 'column',
     TRUE, FALSE, TRUE, TRUE),
    ($1, 'qty', 't99', 'quantity', 'Qty', 'column',
     TRUE, FALSE, FALSE, FALSE),
    ($1, 'amount', 't99', 'decimal', 'Amount', 'column',
     TRUE, FALSE, FALSE, FALSE)"""


async def _ensure_ledger(admin: asyncpg.Connection) -> None:
    """Create the scratch ledger catalog rows, tables and balance caches."""
    await admin.execute("CREATE SCHEMA IF NOT EXISTS t99")
    for table in ("flow", "flow_open"):
        await admin.execute(f"SELECT core.create_entity_table('t99', '{table}', false)")
        await admin.execute(
            f"ALTER TABLE t99.{table}"
            " ADD COLUMN IF NOT EXISTS region text,"
            " ADD COLUMN IF NOT EXISTS category text,"
            " ADD COLUMN IF NOT EXISTS qty numeric,"
            " ADD COLUMN IF NOT EXISTS amount numeric"
        )
        await admin.execute(f"SELECT core.apply_ledger_standards('t99', '{table}')")
        await admin.execute(f"SELECT core.create_entity_table('t99', '{table}_balance', false)")
        await admin.execute(
            f"ALTER TABLE t99.{table}_balance"
            " ADD COLUMN IF NOT EXISTS region text,"
            " ADD COLUMN IF NOT EXISTS category text,"
            " ADD COLUMN IF NOT EXISTS qty numeric NOT NULL DEFAULT 0,"
            " ADD COLUMN IF NOT EXISTS amount numeric NOT NULL DEFAULT 0"
        )
        await admin.execute(
            f"CREATE UNIQUE INDEX IF NOT EXISTS uq_{table}_balance_dims"
            f" ON t99.{table}_balance (tenant_id, region, category)"
        )
    await admin.execute(
        _ENTITY_SQL, FLOW, "t99.flow", "Flow", _ledger_definition(allow_negative=False)
    )
    await admin.execute(
        _ENTITY_SQL,
        FLOW_OPEN,
        "t99.flow_open",
        "Flow Open",
        _ledger_definition(allow_negative=True),
    )
    await admin.execute(_FIELD_SQL, FLOW)
    await admin.execute(_FIELD_SQL, FLOW_OPEN)


async def _drop_ledger(admin: asyncpg.Connection) -> None:
    """Remove every scratch ledger row and table."""
    for key in (FLOW, FLOW_OPEN):
        await admin.execute("DELETE FROM meta.field WHERE entity_key = $1", key)
        await admin.execute("DELETE FROM meta.entity WHERE key = $1", key)
    for table in ("flow_balance", "flow_open_balance", "flow", "flow_open"):
        await admin.execute(f"DROP TABLE IF EXISTS t99.{table}")


async def _make_tenant(admin: asyncpg.Connection, tag: str) -> UUID:
    tenant_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Ledger {tag}",
        f"ledger-{tag}-{tenant_id.hex[:12]}",
    )
    return tenant_id


async def _drop_tenant(admin: asyncpg.Connection, tenant_id: UUID) -> None:
    await admin.execute("DELETE FROM events.outbox WHERE tenant_id = $1", tenant_id)
    await admin.execute("DELETE FROM audit.change_log WHERE tenant_id = $1", tenant_id)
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
async def tenants(admin: asyncpg.Connection) -> AsyncIterator[tuple[UUID, UUID]]:
    await _ensure_ledger(admin)
    tenant_a = await _make_tenant(admin, "a")
    tenant_b = await _make_tenant(admin, "b")
    try:
        yield tenant_a, tenant_b
    finally:
        invalidate_all_cached()
        await _drop_tenant(admin, tenant_a)
        await _drop_tenant(admin, tenant_b)
        await _drop_ledger(admin)
        await close_pool()


def _entry(region: str, category: str, qty: Any, amount: Any) -> LedgerEntry:
    return LedgerEntry(
        dimensions={"region": region, "category": category},
        amounts={"qty": qty, "amount": amount},
    )


async def _balances(
    pool: asyncpg.Pool, tenant_id: UUID, table: str = "flow_balance"
) -> dict[tuple[str, str], dict[str, Decimal]]:
    async with engine_transaction_for_job(tenant_id=tenant_id, pool=pool) as tx:
        rows = await tx.connection.fetch(
            f"SELECT region, category, qty, amount FROM t99.{table} WHERE tenant_id = $1",
            tenant_id,
        )
    return {
        (str(row["region"]), str(row["category"])): {
            "qty": Decimal(str(row["qty"])),
            "amount": Decimal(str(row["amount"])),
        }
        for row in rows
    }


async def _entry_count(pool: asyncpg.Pool, tenant_id: UUID, table: str = "flow") -> int:
    async with engine_transaction_for_job(tenant_id=tenant_id, pool=pool) as tx:
        return int(
            await tx.connection.fetchval(
                f"SELECT count(*) FROM t99.{table} WHERE tenant_id = $1", tenant_id
            )
        )


# ---------------------------------------------------------------------------
# Posting
# ---------------------------------------------------------------------------


async def test_post_entries_happy_path_and_cache(
    engine_pool: asyncpg.Pool, tenants: tuple[UUID, UUID]
) -> None:
    """Posting inserts rows and moves the balance cache in one transaction."""
    tenant_a, _ = tenants
    source_id = uuid.uuid4()
    async with engine_transaction_for_job(tenant_id=tenant_a, pool=engine_pool) as tx:
        ids = await post_entries(
            tx.connection,
            tenant_id=tenant_a,
            entity_key=FLOW,
            source_entity="t99.Source",
            source_id=source_id,
            entries=[
                _entry("north", "a", 5, "50.00"),
                _entry("north", "a", 3, 60),
                _entry("south", "b", 1, 5),
            ],
        )
    assert len(ids) == 3
    assert len(set(ids)) == 3
    assert await _balances(engine_pool, tenant_a) == {
        ("north", "a"): {"qty": Decimal(8), "amount": Decimal(110)},
        ("south", "b"): {"qty": Decimal(1), "amount": Decimal(5)},
    }
    async with engine_transaction_for_job(tenant_id=tenant_a, pool=engine_pool) as tx:
        rows = await tx.connection.fetch(
            "SELECT source_entity, source_id, is_reversal, reversal_of,"
            " region, qty FROM t99.flow WHERE tenant_id = $1 ORDER BY qty",
            tenant_a,
        )
    assert [dict(row) for row in rows] == [
        {
            "source_entity": "t99.Source",
            "source_id": source_id,
            "is_reversal": False,
            "reversal_of": None,
            "region": "south",
            "qty": Decimal(1),
        },
        {
            "source_entity": "t99.Source",
            "source_id": source_id,
            "is_reversal": False,
            "reversal_of": None,
            "region": "north",
            "qty": Decimal(3),
        },
        {
            "source_entity": "t99.Source",
            "source_id": source_id,
            "is_reversal": False,
            "reversal_of": None,
            "region": "north",
            "qty": Decimal(5),
        },
    ]


async def test_post_entries_validates_dimensions_and_amounts(
    engine_pool: asyncpg.Pool, tenants: tuple[UUID, UUID]
) -> None:
    """Exact keys, present dimensions and numeric amounts, or a 400."""
    tenant_a, _ = tenants
    bad_entries = [
        LedgerEntry(dimensions={"region": "north"}, amounts={"qty": 1, "amount": 1}),
        LedgerEntry(
            dimensions={"region": "north", "category": "a", "extra": 1},
            amounts={"qty": 1, "amount": 1},
        ),
        LedgerEntry(dimensions={"region": None, "category": "a"}, amounts={"qty": 1, "amount": 1}),
        LedgerEntry(dimensions={"region": "north", "category": "a"}, amounts={"qty": 1}),
        LedgerEntry(
            dimensions={"region": "north", "category": "a"},
            amounts={"qty": 1, "amount": "abc"},
        ),
        LedgerEntry(
            dimensions={"region": "north", "category": "a"},
            amounts={"qty": True, "amount": 1},
        ),
        LedgerEntry(
            dimensions={"region": "north", "category": "a"},
            amounts={"qty": "Infinity", "amount": 1},
        ),
    ]
    for entry in bad_entries:
        async with engine_transaction_for_job(tenant_id=tenant_a, pool=engine_pool) as tx:
            with pytest.raises(errors.ValidationError):
                await post_entries(
                    tx.connection,
                    tenant_id=tenant_a,
                    entity_key=FLOW,
                    source_entity="t99.Source",
                    source_id=uuid.uuid4(),
                    entries=[entry],
                )
    async with engine_transaction_for_job(tenant_id=tenant_a, pool=engine_pool) as tx:
        with pytest.raises(errors.ValidationError, match="at least one entry"):
            await post_entries(
                tx.connection,
                tenant_id=tenant_a,
                entity_key=FLOW,
                source_entity="t99.Source",
                source_id=uuid.uuid4(),
                entries=[],
            )
    assert await _entry_count(engine_pool, tenant_a) == 0


async def test_post_entries_rejects_unknown_and_non_ledger_entities(
    engine_pool: asyncpg.Pool, tenants: tuple[UUID, UUID]
) -> None:
    """Unknown entities read as 404; plain entities refuse the ledger path."""
    tenant_a, _ = tenants
    async with engine_transaction_for_job(tenant_id=tenant_a, pool=engine_pool) as tx:
        with pytest.raises(errors.NotFound, match="Unknown entity"):
            await post_entries(
                tx.connection,
                tenant_id=tenant_a,
                entity_key="t99.Missing",
                source_entity="t99.Source",
                source_id=uuid.uuid4(),
                entries=[_entry("north", "a", 1, 1)],
            )
    async with engine_transaction_for_job(tenant_id=tenant_a, pool=engine_pool) as tx:
        with pytest.raises(errors.ValidationError, match="not a ledger entity"):
            await post_entries(
                tx.connection,
                tenant_id=tenant_a,
                entity_key="core.Company",
                source_entity="t99.Source",
                source_id=uuid.uuid4(),
                entries=[_entry("north", "a", 1, 1)],
            )


async def test_post_negative_balance_refused(
    engine_pool: asyncpg.Pool, tenants: tuple[UUID, UUID]
) -> None:
    """A strict ledger refuses postings that would drive a balance below zero."""
    tenant_a, _ = tenants
    async with engine_transaction_for_job(tenant_id=tenant_a, pool=engine_pool) as tx:
        await post_entries(
            tx.connection,
            tenant_id=tenant_a,
            entity_key=FLOW,
            source_entity="t99.Source",
            source_id=uuid.uuid4(),
            entries=[_entry("north", "a", 10, 100)],
        )
    async with engine_transaction_for_job(tenant_id=tenant_a, pool=engine_pool) as tx:
        with pytest.raises(errors.ValidationError, match="would go negative"):
            await post_entries(
                tx.connection,
                tenant_id=tenant_a,
                entity_key=FLOW,
                source_entity="t99.Source",
                source_id=uuid.uuid4(),
                entries=[_entry("north", "a", -15, -150)],
            )
    # Refused before any write: the row and the cache are untouched.
    assert await _entry_count(engine_pool, tenant_a) == 1
    assert await _balances(engine_pool, tenant_a) == {
        ("north", "a"): {"qty": Decimal(10), "amount": Decimal(100)}
    }


async def test_post_negative_balance_allowed_when_configured(
    engine_pool: asyncpg.Pool, tenants: tuple[UUID, UUID]
) -> None:
    """``allow_negative: true`` ledgers accept negative balances."""
    tenant_a, _ = tenants
    async with engine_transaction_for_job(tenant_id=tenant_a, pool=engine_pool) as tx:
        await post_entries(
            tx.connection,
            tenant_id=tenant_a,
            entity_key=FLOW_OPEN,
            source_entity="t99.Source",
            source_id=uuid.uuid4(),
            entries=[_entry("north", "a", -5, -50)],
        )
    assert await _balances(engine_pool, tenant_a, table="flow_open_balance") == {
        ("north", "a"): {"qty": Decimal(-5), "amount": Decimal(-50)}
    }


# ---------------------------------------------------------------------------
# Reversal
# ---------------------------------------------------------------------------


async def test_reverse_entries_links_negates_and_moves_cache(
    engine_pool: asyncpg.Pool, tenants: tuple[UUID, UUID]
) -> None:
    """Cancelling appends negated, linked rows and zeroes the cache."""
    tenant_a, _ = tenants
    source_id = uuid.uuid4()
    async with engine_transaction_for_job(tenant_id=tenant_a, pool=engine_pool) as tx:
        original_ids = await post_entries(
            tx.connection,
            tenant_id=tenant_a,
            entity_key=FLOW,
            source_entity="t99.Source",
            source_id=source_id,
            entries=[_entry("north", "a", 5, 50), _entry("south", "b", 3, 30)],
        )
    async with engine_transaction_for_job(tenant_id=tenant_a, pool=engine_pool) as tx:
        reversals = await reverse_entries(
            tx.connection, tenant_id=tenant_a, source_entity="t99.Source", source_id=source_id
        )
    assert len(reversals) == 2
    assert {item.reversal_of for item in reversals} == set(original_ids)
    assert all(item.ledger_entity == FLOW for item in reversals)
    assert sorted(item.amounts["qty"] for item in reversals) == [Decimal(-5), Decimal(-3)]
    assert await _balances(engine_pool, tenant_a) == {
        ("north", "a"): {"qty": Decimal(0), "amount": Decimal(0)},
        ("south", "b"): {"qty": Decimal(0), "amount": Decimal(0)},
    }
    assert await _entry_count(engine_pool, tenant_a) == 4


async def test_reverse_is_idempotent(engine_pool: asyncpg.Pool, tenants: tuple[UUID, UUID]) -> None:
    """Reversing twice returns the existing reversal without new writes."""
    tenant_a, _ = tenants
    source_id = uuid.uuid4()
    async with engine_transaction_for_job(tenant_id=tenant_a, pool=engine_pool) as tx:
        await post_entries(
            tx.connection,
            tenant_id=tenant_a,
            entity_key=FLOW,
            source_entity="t99.Source",
            source_id=source_id,
            entries=[_entry("north", "a", 5, 50)],
        )
    async with engine_transaction_for_job(tenant_id=tenant_a, pool=engine_pool) as tx:
        first = await reverse_entries(
            tx.connection, tenant_id=tenant_a, source_entity="t99.Source", source_id=source_id
        )
    async with engine_transaction_for_job(tenant_id=tenant_a, pool=engine_pool) as tx:
        second = await reverse_entries(
            tx.connection, tenant_id=tenant_a, source_entity="t99.Source", source_id=source_id
        )
    assert [item.id for item in second] == [item.id for item in first]
    assert await _entry_count(engine_pool, tenant_a) == 2
    assert await _balances(engine_pool, tenant_a) == {
        ("north", "a"): {"qty": Decimal(0), "amount": Decimal(0)}
    }


async def test_reverse_unknown_source_is_not_found(
    engine_pool: asyncpg.Pool, tenants: tuple[UUID, UUID]
) -> None:
    """A source with no entries reads as 404, never an empty success."""
    tenant_a, _ = tenants
    async with engine_transaction_for_job(tenant_id=tenant_a, pool=engine_pool) as tx:
        with pytest.raises(errors.NotFound, match="No ledger entries"):
            await reverse_entries(
                tx.connection,
                tenant_id=tenant_a,
                source_entity="t99.Source",
                source_id=uuid.uuid4(),
            )


async def test_reverse_cross_tenant_is_not_found(
    engine_pool: asyncpg.Pool, tenants: tuple[UUID, UUID]
) -> None:
    """Tenant B cannot reverse (or see) tenant A's postings."""
    tenant_a, tenant_b = tenants
    source_id = uuid.uuid4()
    async with engine_transaction_for_job(tenant_id=tenant_a, pool=engine_pool) as tx:
        await post_entries(
            tx.connection,
            tenant_id=tenant_a,
            entity_key=FLOW,
            source_entity="t99.Source",
            source_id=source_id,
            entries=[_entry("north", "a", 5, 50)],
        )
    async with engine_transaction_for_job(tenant_id=tenant_b, pool=engine_pool) as tx:
        with pytest.raises(errors.NotFound, match="No ledger entries"):
            await reverse_entries(
                tx.connection,
                tenant_id=tenant_b,
                source_entity="t99.Source",
                source_id=source_id,
            )
        assert (
            await tx.connection.fetchval(
                "SELECT count(*) FROM t99.flow WHERE tenant_id = $1", tenant_b
            )
            == 0
        )
    assert await _entry_count(engine_pool, tenant_a) == 1


# ---------------------------------------------------------------------------
# Immutability and concurrency
# ---------------------------------------------------------------------------


async def test_ledger_rows_reject_update_and_delete(
    admin: asyncpg.Connection, engine_pool: asyncpg.Pool, tenants: tuple[UUID, UUID]
) -> None:
    """UPDATE/DELETE are refused for the engine role and the table owner."""
    tenant_a, _ = tenants
    source_id = uuid.uuid4()
    async with engine_transaction_for_job(tenant_id=tenant_a, pool=engine_pool) as tx:
        await post_entries(
            tx.connection,
            tenant_id=tenant_a,
            entity_key=FLOW,
            source_entity="t99.Source",
            source_id=source_id,
            entries=[_entry("north", "a", 5, 50)],
        )
    async with engine_transaction_for_job(tenant_id=tenant_a, pool=engine_pool) as tx:
        with pytest.raises(asyncpg.RaiseError, match="append-only"):
            await tx.connection.execute(
                "UPDATE t99.flow SET qty = 6 WHERE tenant_id = $1", tenant_a
            )
    async with engine_transaction_for_job(tenant_id=tenant_a, pool=engine_pool) as tx:
        with pytest.raises(asyncpg.RaiseError, match="append-only"):
            await tx.connection.execute("DELETE FROM t99.flow WHERE tenant_id = $1", tenant_a)

    # The table owner (superuser) is refused too: the trigger fires per row.
    # Each refused statement runs in its own transaction: a trigger raise
    # aborts the surrounding transaction, so sharing one would poison the
    # statements after the first failure.
    async def _owner_denied(statement: str) -> None:
        async with admin.transaction():
            with pytest.raises(asyncpg.RaiseError, match="append-only"):
                await admin.execute(statement, tenant_a)

    await _owner_denied("UPDATE t99.flow SET qty = 6 WHERE tenant_id = $1")
    await _owner_denied("DELETE FROM t99.flow WHERE tenant_id = $1")
    # The cache table stays writable: the service path depends on it.
    async with engine_transaction_for_job(tenant_id=tenant_a, pool=engine_pool) as tx:
        await tx.connection.execute(
            "UPDATE t99.flow_balance SET qty = qty WHERE tenant_id = $1", tenant_a
        )


async def test_concurrent_postings_on_one_dimension_stay_consistent(
    engine_pool: asyncpg.Pool, tenants: tuple[UUID, UUID]
) -> None:
    """Ten parallel postings serialise on the advisory lock: nothing is lost."""
    tenant_a, _ = tenants

    async def _post(index: int) -> None:
        async with engine_transaction_for_job(tenant_id=tenant_a, pool=engine_pool) as tx:
            await post_entries(
                tx.connection,
                tenant_id=tenant_a,
                entity_key=FLOW,
                source_entity="t99.Source",
                source_id=uuid.uuid4(),
                entries=[_entry("north", "a", 1, index)],
            )

    await asyncio.gather(*(_post(index) for index in range(10)))
    assert await _balances(engine_pool, tenant_a) == {
        ("north", "a"): {"qty": Decimal(10), "amount": Decimal(45)}
    }
    assert await _entry_count(engine_pool, tenant_a) == 10


# ---------------------------------------------------------------------------
# Rebuild
# ---------------------------------------------------------------------------


async def _snapshot(
    pool: asyncpg.Pool, tenant_id: UUID, table: str = "flow_balance"
) -> list[tuple[Any, ...]]:
    async with engine_transaction_for_job(tenant_id=tenant_id, pool=pool) as tx:
        rows = await tx.connection.fetch(
            f"SELECT region, category, qty::text, amount::text FROM t99.{table}"
            " WHERE tenant_id = $1 ORDER BY region, category",
            tenant_id,
        )
    return [tuple(row) for row in rows]


async def test_rebuild_reproduces_cache_exactly(
    engine_pool: asyncpg.Pool, tenants: tuple[UUID, UUID]
) -> None:
    """Acceptance: postings plus reversals rebuild to the identical cache."""
    tenant_a, _ = tenants
    rng = random.Random(46)
    regions = ["north", "south", "east"]
    categories = ["a", "b"]
    sources: list[UUID] = []
    async with engine_transaction_for_job(tenant_id=tenant_a, pool=engine_pool) as tx:
        for _ in range(20):
            source_id = uuid.uuid4()
            sources.append(source_id)
            await post_entries(
                tx.connection,
                tenant_id=tenant_a,
                entity_key=FLOW,
                source_entity="t99.Source",
                source_id=source_id,
                entries=[
                    _entry(
                        rng.choice(regions),
                        rng.choice(categories),
                        rng.randint(1, 9),
                        rng.randint(10, 90),
                    )
                    for _ in range(rng.randint(1, 3))
                ],
            )
    async with engine_transaction_for_job(tenant_id=tenant_a, pool=engine_pool) as tx:
        for source_id in sources[:7]:
            await reverse_entries(
                tx.connection,
                tenant_id=tenant_a,
                source_entity="t99.Source",
                source_id=source_id,
            )
    before = await _snapshot(engine_pool, tenant_a)
    async with engine_transaction_for_job(tenant_id=tenant_a, pool=engine_pool) as tx:
        report = await rebuild_balances(tx.connection, tenant_id=tenant_a)
    assert report.fixed == 0
    # Scoped to the scratch entities: a build with a real ledger module reports that ledger too.
    assert [item.entity for item in report.entities if item.entity.startswith("t99.")] == [
        FLOW,
        FLOW_OPEN,
    ]
    assert await _snapshot(engine_pool, tenant_a) == before


async def test_rebuild_repairs_corrupted_cache_and_reports_drift(
    engine_pool: asyncpg.Pool, tenants: tuple[UUID, UUID]
) -> None:
    """Corrupt the cache three ways: the rebuild repairs it and counts how."""
    tenant_a, _ = tenants
    async with engine_transaction_for_job(tenant_id=tenant_a, pool=engine_pool) as tx:
        await post_entries(
            tx.connection,
            tenant_id=tenant_a,
            entity_key=FLOW,
            source_entity="t99.Source",
            source_id=uuid.uuid4(),
            entries=[_entry("north", "a", 5, 50), _entry("south", "b", 3, 30)],
        )
        # Wrong value, deleted row, and a phantom row with no entries.
        await tx.connection.execute(
            "UPDATE t99.flow_balance SET qty = 999 WHERE tenant_id = $1 AND region = 'north'",
            tenant_a,
        )
        await tx.connection.execute(
            "DELETE FROM t99.flow_balance WHERE tenant_id = $1 AND region = 'south'",
            tenant_a,
        )
        await tx.connection.execute(
            "INSERT INTO t99.flow_balance (tenant_id, name, region, category, qty, amount)"
            " VALUES ($1, 'BAL-GHOST', 'ghost', 'z', 1, 1)",
            tenant_a,
        )
    async with engine_transaction_for_job(tenant_id=tenant_a, pool=engine_pool) as tx:
        report = await rebuild_balances(tx.connection, tenant_id=tenant_a, entity_key=FLOW)
    assert [(item.entity, item.fixed) for item in report.entities] == [(FLOW, 3)]
    (result,) = report.entities
    assert (result.inserted, result.updated, result.deleted) == (1, 1, 1)
    assert await _balances(engine_pool, tenant_a) == {
        ("north", "a"): {"qty": Decimal(5), "amount": Decimal(50)},
        ("south", "b"): {"qty": Decimal(3), "amount": Decimal(30)},
    }
    async with engine_transaction_for_job(tenant_id=tenant_a, pool=engine_pool) as tx:
        again = await rebuild_balances(tx.connection, tenant_id=tenant_a, entity_key=FLOW)
    assert again.fixed == 0


async def test_rebuild_unknown_entity_is_not_found(
    engine_pool: asyncpg.Pool, tenants: tuple[UUID, UUID]
) -> None:
    """Rebuilding a missing or non-ledger entity fails clearly."""
    tenant_a, _ = tenants
    async with engine_transaction_for_job(tenant_id=tenant_a, pool=engine_pool) as tx:
        with pytest.raises(errors.NotFound, match="Unknown entity"):
            await rebuild_balances(tx.connection, tenant_id=tenant_a, entity_key="t99.Missing")
        with pytest.raises(errors.ValidationError, match="not a ledger entity"):
            await rebuild_balances(tx.connection, tenant_id=tenant_a, entity_key="core.Company")


async def test_rebuild_is_tenant_scoped(
    engine_pool: asyncpg.Pool, tenants: tuple[UUID, UUID]
) -> None:
    """One tenant's rebuild never touches another tenant's cache."""
    tenant_a, tenant_b = tenants
    async with engine_transaction_for_job(tenant_id=tenant_a, pool=engine_pool) as tx:
        await post_entries(
            tx.connection,
            tenant_id=tenant_a,
            entity_key=FLOW,
            source_entity="t99.Source",
            source_id=uuid.uuid4(),
            entries=[_entry("north", "a", 5, 50)],
        )
    async with engine_transaction_for_job(tenant_id=tenant_b, pool=engine_pool) as tx:
        report = await rebuild_balances(tx.connection, tenant_id=tenant_b)
    assert report.fixed == 0
    assert await _balances(engine_pool, tenant_b) == {}
    assert await _balances(engine_pool, tenant_a) == {
        ("north", "a"): {"qty": Decimal(5), "amount": Decimal(50)}
    }


# ---------------------------------------------------------------------------
# Compiled metadata
# ---------------------------------------------------------------------------


async def test_compiled_ledger_surfaced_for_both_entities(
    engine_pool: asyncpg.Pool, tenants: tuple[UUID, UUID]
) -> None:
    """The compiled document carries the ledger block the service enforces."""
    tenant_a, _ = tenants
    async with engine_transaction_for_job(tenant_id=tenant_a, pool=engine_pool) as tx:
        strict, _ = await get_compiled_entity(tx, tenant_id=tenant_a, entity_key=FLOW)
        permissive, _ = await get_compiled_entity(tx, tenant_id=tenant_a, entity_key=FLOW_OPEN)
    assert strict.ledger is not None
    assert strict.ledger.dimensions == ["region", "category"]
    assert strict.ledger.amounts == ["qty", "amount"]
    assert strict.ledger.allow_negative is False
    assert permissive.ledger is not None
    assert permissive.ledger.allow_negative is True


async def test_compile_rejects_dropped_dimension(
    admin: asyncpg.Connection, engine_pool: asyncpg.Pool, tenants: tuple[UUID, UUID]
) -> None:
    """A patch that removes a dimension fails at compile with entity + layer."""
    tenant_a, _ = tenants
    await admin.execute(
        "UPDATE meta.field SET is_active = false WHERE entity_key = $1 AND fieldname = 'category'",
        FLOW,
    )
    try:
        async with engine_transaction_for_job(tenant_id=tenant_a, pool=engine_pool) as tx:
            with pytest.raises(MetadataCompileError, match=r"\[t99\.Flow\]\[ledger\]"):
                await get_compiled_entity(tx, tenant_id=tenant_a, entity_key=FLOW)
    finally:
        await admin.execute(
            "UPDATE meta.field SET is_active = true"
            " WHERE entity_key = $1 AND fieldname = 'category'",
            FLOW,
        )
        invalidate_all_cached()


# ---------------------------------------------------------------------------
# Voucher-detail (`extra`) columns (issue #59)
# ---------------------------------------------------------------------------

EXTRA = "t99.FlowNote"

_EXTRA_DEFINITION: dict[str, Any] = {
    "entity": "FlowNote",
    "module": "t99",
    "table": "t99.flow_note",
    "label": "Flow Note",
    "fields": [
        {"name": "region", "type": "data"},
        {"name": "qty", "type": "quantity"},
        {"name": "memo", "type": "data"},
    ],
}


async def _ensure_extra_ledger(admin: asyncpg.Connection) -> None:
    """Scratch ledger with one voucher-detail column (`memo`, issue #59)."""
    await admin.execute("SELECT core.create_entity_table('t99', 'flow_note', false)")
    await admin.execute(
        "ALTER TABLE t99.flow_note"
        " ADD COLUMN IF NOT EXISTS region text,"
        " ADD COLUMN IF NOT EXISTS qty numeric,"
        " ADD COLUMN IF NOT EXISTS memo text"
    )
    await admin.execute("SELECT core.apply_ledger_standards('t99', 'flow_note')")
    await admin.execute("SELECT core.create_entity_table('t99', 'flow_note_balance', false)")
    await admin.execute(
        "ALTER TABLE t99.flow_note_balance"
        " ADD COLUMN IF NOT EXISTS region text,"
        " ADD COLUMN IF NOT EXISTS qty numeric NOT NULL DEFAULT 0"
    )
    await admin.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_flow_note_balance_dims"
        " ON t99.flow_note_balance (tenant_id, region)"
    )
    definition = dict(_EXTRA_DEFINITION)
    definition["ledger"] = {"dimensions": ["region"], "amounts": ["qty"]}
    await admin.execute(_ENTITY_SQL, EXTRA, "t99.flow_note", "Flow Note", json.dumps(definition))
    await admin.execute(
        "INSERT INTO meta.field"
        " (entity_key, fieldname, module, fieldtype, label, storage,"
        "  required, read_only, in_list_view, in_filter)"
        " VALUES"
        "  ($1, 'region', 't99', 'data', 'Region', 'column', TRUE, FALSE, TRUE, TRUE),"
        "  ($1, 'qty', 't99', 'quantity', 'Qty', 'column', TRUE, FALSE, FALSE, FALSE),"
        "  ($1, 'memo', 't99', 'data', 'Memo', 'column', FALSE, FALSE, FALSE, FALSE)",
        EXTRA,
    )


async def _drop_extra_ledger(admin: asyncpg.Connection) -> None:
    """Remove the scratch extra ledger."""
    await admin.execute("DELETE FROM meta.field WHERE entity_key = $1", EXTRA)
    await admin.execute("DELETE FROM meta.entity WHERE key = $1", EXTRA)
    for table in ("flow_note_balance", "flow_note"):
        await admin.execute(f"DROP TABLE IF EXISTS t99.{table}")


@pytest_asyncio.fixture
async def extra_ledger(
    admin: asyncpg.Connection, tenants: tuple[UUID, UUID]
) -> AsyncIterator[tuple[UUID, UUID]]:
    """Base ledgers plus the extra-column ledger."""
    await _ensure_extra_ledger(admin)
    try:
        yield tenants
    finally:
        await _drop_extra_ledger(admin)


def _noted(region: str, qty: Any, memo: Any) -> LedgerEntry:
    return LedgerEntry(dimensions={"region": region}, amounts={"qty": qty}, extra={"memo": memo})


async def test_extra_rides_the_insert_but_not_the_cache(
    engine_pool: asyncpg.Pool, extra_ledger: tuple[UUID, UUID]
) -> None:
    """Voucher details land on the row; the cache still sums amounts only."""
    tenant_a, _ = extra_ledger
    source_id = uuid.uuid4()
    async with engine_transaction_for_job(tenant_id=tenant_a, pool=engine_pool) as tx:
        await post_entries(
            tx.connection,
            tenant_id=tenant_a,
            entity_key=EXTRA,
            source_entity="t99.Source",
            source_id=source_id,
            entries=[_noted("north", 5, "first posting")],
        )
    async with engine_transaction_for_job(tenant_id=tenant_a, pool=engine_pool) as tx:
        row = await tx.connection.fetchrow(
            "SELECT region, qty, memo FROM t99.flow_note WHERE tenant_id = $1", tenant_a
        )
        assert row is not None
        assert (str(row["region"]), Decimal(str(row["qty"])), str(row["memo"])) == (
            "north",
            Decimal(5),
            "first posting",
        )
        cached = await tx.connection.fetch(
            "SELECT region, qty FROM t99.flow_note_balance WHERE tenant_id = $1", tenant_a
        )
        assert [(str(item["region"]), Decimal(str(item["qty"]))) for item in cached] == [
            ("north", Decimal(5))
        ]


async def test_extra_unknown_key_rejected(
    engine_pool: asyncpg.Pool, extra_ledger: tuple[UUID, UUID]
) -> None:
    """Extra keys must name declared voucher-detail fields (400)."""
    tenant_a, _ = extra_ledger
    async with engine_transaction_for_job(tenant_id=tenant_a, pool=engine_pool) as tx:
        with pytest.raises(errors.ValidationError, match="extra"):
            await post_entries(
                tx.connection,
                tenant_id=tenant_a,
                entity_key=EXTRA,
                source_entity="t99.Source",
                source_id=uuid.uuid4(),
                entries=[
                    LedgerEntry(
                        dimensions={"region": "north"},
                        amounts={"qty": 1},
                        extra={"nope": 1},
                    )
                ],
            )
    assert await _entry_count(engine_pool, tenant_a, table="flow_note") == 0


async def test_extra_unmappable_type_rejected(
    admin: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    extra_ledger: tuple[UUID, UUID],
) -> None:
    """A voucher-detail field without a column cast fails loudly, not silently."""
    tenant_a, _ = extra_ledger
    await admin.execute(
        "INSERT INTO meta.field"
        " (entity_key, fieldname, module, fieldtype, label, storage,"
        "  required, read_only, in_list_view, in_filter)"
        " VALUES ($1, 'items', 't99', 'table', 'Items', 'column',"
        "  FALSE, FALSE, FALSE, FALSE)",
        EXTRA,
    )
    try:
        async with engine_transaction_for_job(tenant_id=tenant_a, pool=engine_pool) as tx:
            with pytest.raises(errors.IntegrationError, match="cannot ride ledger postings"):
                await post_entries(
                    tx.connection,
                    tenant_id=tenant_a,
                    entity_key=EXTRA,
                    source_entity="t99.Source",
                    source_id=uuid.uuid4(),
                    entries=[_noted("north", 1, "x")],
                )
    finally:
        await admin.execute(
            "DELETE FROM meta.field WHERE entity_key = $1 AND fieldname = 'items'", EXTRA
        )


async def test_extra_undefined_column_is_integration_error(
    admin: asyncpg.Connection,
    engine_pool: asyncpg.Pool,
    extra_ledger: tuple[UUID, UUID],
) -> None:
    """A declared detail field missing from the table names the migration fix."""
    tenant_a, _ = extra_ledger
    await admin.execute(
        "INSERT INTO meta.field"
        " (entity_key, fieldname, module, fieldtype, label, storage,"
        "  required, read_only, in_list_view, in_filter)"
        " VALUES ($1, 'ghost', 't99', 'data', 'Ghost', 'column',"
        "  FALSE, FALSE, FALSE, FALSE)",
        EXTRA,
    )
    try:
        async with engine_transaction_for_job(tenant_id=tenant_a, pool=engine_pool) as tx:
            with pytest.raises(errors.IntegrationError, match="missing a declared column"):
                await post_entries(
                    tx.connection,
                    tenant_id=tenant_a,
                    entity_key=EXTRA,
                    source_entity="t99.Source",
                    source_id=uuid.uuid4(),
                    entries=[
                        LedgerEntry(
                            dimensions={"region": "north"},
                            amounts={"qty": 1},
                            extra={"memo": "x", "ghost": "y"},
                        )
                    ],
                )
    finally:
        await admin.execute(
            "DELETE FROM meta.field WHERE entity_key = $1 AND fieldname = 'ghost'", EXTRA
        )


async def test_reversal_copies_extra(
    engine_pool: asyncpg.Pool, extra_ledger: tuple[UUID, UUID]
) -> None:
    """Reversals carry the original's voucher details, idempotently."""
    tenant_a, _ = extra_ledger
    source_id = uuid.uuid4()
    async with engine_transaction_for_job(tenant_id=tenant_a, pool=engine_pool) as tx:
        await post_entries(
            tx.connection,
            tenant_id=tenant_a,
            entity_key=EXTRA,
            source_entity="t99.Source",
            source_id=source_id,
            entries=[_noted("north", 5, "keep me")],
        )
    async with engine_transaction_for_job(tenant_id=tenant_a, pool=engine_pool) as tx:
        reversals = await reverse_entries(
            tx.connection, tenant_id=tenant_a, source_entity="t99.Source", source_id=source_id
        )
        assert len(reversals) == 1
        assert reversals[0].extra == {"memo": "keep me"}
        assert reversals[0].amounts == {"qty": Decimal(-5)}
    async with engine_transaction_for_job(tenant_id=tenant_a, pool=engine_pool) as tx:
        stored = await tx.connection.fetch(
            "SELECT memo, qty, is_reversal FROM t99.flow_note"
            " WHERE tenant_id = $1 ORDER BY qty DESC",
            tenant_a,
        )
        assert [str(row["memo"]) for row in stored] == ["keep me", "keep me"]
        assert [bool(row["is_reversal"]) for row in stored] == [False, True]
    async with engine_transaction_for_job(tenant_id=tenant_a, pool=engine_pool) as tx:
        again = await reverse_entries(
            tx.connection, tenant_id=tenant_a, source_entity="t99.Source", source_id=source_id
        )
        assert [item.extra for item in again] == [{"memo": "keep me"}]


async def test_plain_ledgers_carry_no_extra(
    engine_pool: asyncpg.Pool, tenants: tuple[UUID, UUID]
) -> None:
    """Stock-style ledgers resolve zero extra columns and reject extras."""
    tenant_a, _ = tenants
    assert LedgerEntry(dimensions={}, amounts={}).extra == {}
    async with engine_transaction_for_job(tenant_id=tenant_a, pool=engine_pool) as tx:
        with pytest.raises(errors.ValidationError, match="extra"):
            await post_entries(
                tx.connection,
                tenant_id=tenant_a,
                entity_key=FLOW,
                source_entity="t99.Source",
                source_id=uuid.uuid4(),
                entries=[
                    LedgerEntry(
                        dimensions={"region": "north", "category": "a"},
                        amounts={"qty": 1, "amount": 1},
                        extra={"memo": "x"},
                    )
                ],
            )
    assert await _entry_count(engine_pool, tenant_a) == 0


class _CountingWrites:
    """Connection proxy that records the write statements sent to Postgres."""

    def __init__(self, connection: Any) -> None:
        self._connection = connection
        self.writes: list[str] = []

    async def fetch(self, query: str, *args: Any) -> Any:
        if query.split(None, 1)[0].upper() in {"INSERT", "UPDATE", "DELETE"}:
            self.writes.append(query.split(None, 3)[2])
        return await self._connection.fetch(query, *args)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._connection, name)


#: The audit log as :class:`_CountingWrites` names it.
_AUDIT = '"audit"."change_log"'


async def test_posting_stays_set_based(
    engine_pool: asyncpg.Pool, tenants: tuple[UUID, UUID]
) -> None:
    """A posting is one entry INSERT and one balance upsert, whatever its size (#356)."""
    tenant_a, _ = tenants
    for size in (3, 120):
        async with engine_transaction_for_job(tenant_id=tenant_a, pool=engine_pool) as tx:
            counting = _CountingWrites(tx.connection.unscoped)
            connection = TenantConnection(counting, tenant_a)
            source_id = uuid.uuid4()
            await post_entries(
                connection,
                tenant_id=tenant_a,
                entity_key=FLOW,
                source_entity="t99.Source",
                source_id=source_id,
                entries=[_entry(f"r{i % 7}", "a", 1, 1) for i in range(size)],
            )
            # The entry table is an entity table: its audit rows are one more
            # INSERT, whatever the posting's size (issue #357).
            assert counting.writes == ['"t99"."flow"', _AUDIT, '"t99"."flow_balance"']
            counting.writes.clear()
            await reverse_entries(
                connection, tenant_id=tenant_a, source_entity="t99.Source", source_id=source_id
            )
            assert counting.writes == ['"t99"."flow"', _AUDIT, '"t99"."flow_balance"']
