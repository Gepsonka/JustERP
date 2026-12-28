"""The typed copies of records made in the app never say anything else than the records (#564).

``custom`` is the truth. A list filters by a copy only when it is complete, every
write fills it, and what a write past the write layer does to it is found and
repaired.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncIterator, Iterator
from typing import Any
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from erp_cli.cli import app as cli
from erp_core.custom_entities.applied import CustomEntity, applied_entity
from erp_core.custom_entities.upkeep import FILL_JOB, find_differences
from erp_core.data import WriteError, insert, raw_write, update
from erp_core.data.connection import TenantConnection
from erp_core.data.writes import Table
from erp_core.db import close_pool, engine_transaction_for_job
from erp_core.kernel.schema.records import COPY_COLUMNS
from erp_core.metadata.compiler import get_compiled_entity
from erp_core.metadata.index_builds import build_waiting_indexes
from erp_core.metadata.indexes import (
    IndexManagementError,
    drop_orphan_custom_field_indexes,
    ensure_custom_field_index,
    propose_custom_field_indexes,
)
from erp_core.store import entity_write_table
from erp_worker import custom_entities as jobs
from erp_worker.runner import DetachedContext, HandlerContext
from isolation_kit import Company, drop_companies, make_company
from made_entities import VEHICLE, apply, make_vehicles, with_field
from typer.testing import CliRunner

pytestmark = pytest.mark.db

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")
VEHICLES = "/api/v1/resource/custom.Vehicle"
FILTERED = with_field(VEHICLE, name="seats", in_filter=True)


@pytest_asyncio.fixture
async def admin() -> AsyncIterator[asyncpg.Connection]:
    connection = await asyncpg.connect(ADMIN_DSN)
    try:
        yield connection
    finally:
        await connection.close()
        await close_pool()


@pytest_asyncio.fixture
async def company(admin: asyncpg.Connection) -> AsyncIterator[Company]:
    made = await make_company(admin, "copies", ["crm"])
    try:
        await make_vehicles(made)
        yield made
    finally:
        await drop_companies(admin, [made])


@pytest_asyncio.fixture
async def pool() -> AsyncIterator[asyncpg.Pool]:
    made = await asyncpg.create_pool(ADMIN_DSN, min_size=1, max_size=2, statement_cache_size=0)
    try:
        yield made
    finally:
        await made.close()


_RECORD_INDEXES = (
    "SELECT i.indexrelid, i.indisvalid FROM pg_index i"
    " JOIN pg_class t ON t.oid = i.indrelid"
    " WHERE t.relnamespace = 'core'::regnamespace AND t.relname LIKE 'record%'"
    " ORDER BY i.indexrelid"
)


async def _entity(pool: asyncpg.Pool, company: Company) -> CustomEntity:
    async with engine_transaction_for_job(tenant_id=company.tenant_id, pool=pool) as tx:
        found = await applied_entity(
            tx.connection, tenant_id=company.tenant_id, key="custom.Vehicle"
        )
    assert found is not None
    return found


async def _differences(pool: asyncpg.Pool, company: Company) -> dict[str, int]:
    async with engine_transaction_for_job(tenant_id=company.tenant_id, pool=pool) as tx:
        found = await find_differences(tx.connection, tenant_id=company.tenant_id)
    return {item.field: item.records for item in found}


async def _seats(company: Company, seats: int) -> list[str]:
    where = json.dumps({"field": "seats", "op": "=", "value": seats})
    found = await company.ok("GET", VEHICLES, params={"filters": where, "order_by": "title"})
    return [item["title"] for item in found["items"]]


async def _fill(pool: asyncpg.Pool, company: Company) -> None:
    entity = await _entity(pool, company)
    ctx = DetachedContext(tenant_id=company.tenant_id, event_id=None, engine_pool=pool)
    await jobs.fill_record_copies(ctx, str(entity.id), str(UUID(int=0)))


async def test_a_copy_is_used_only_when_every_record_has_it(
    company: Company, admin: asyncpg.Connection, pool: asyncpg.Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    for number in range(5):
        await company.create("custom.Vehicle", {"title": f"T{number}", "seats": number % 2})
    await apply(company, FILTERED)
    entity = await _entity(pool, company)
    copy = next(copy for copy in entity.copies if copy.field == "seats")
    assert copy.is_complete is False
    assert await _seats(company, 1) == ["T1", "T3"]
    # Writes fill it already, the older records have nothing.
    await company.create("custom.Vehicle", {"title": "T5", "seats": 1})
    held = await admin.fetchval(
        f"SELECT count({copy.column}) FROM core.record WHERE tenant_id = $1",  # noqa: S608 a column
        company.tenant_id,
    )
    assert held == 1
    assert await _seats(company, 1) == ["T1", "T3", "T5"]
    job = await admin.fetchval(
        "SELECT count(*) FROM queue.q_default WHERE message ->> 'handler' = $1"
        " AND message ->> 'tenant_id' = $2",
        FILL_JOB,
        str(company.tenant_id),
    )
    assert job == 1
    monkeypatch.setattr("erp_core.custom_entities.upkeep.PORTION", 2)
    await _fill(pool, company)
    entity = await _entity(pool, company)
    assert all(copy.is_complete for copy in entity.copies)
    assert await _seats(company, 1) == ["T1", "T3", "T5"]
    assert await _differences(pool, company) == {}


async def test_a_text_that_is_too_long_leaves_the_field_without_a_copy(
    company: Company, pool: asyncpg.Pool
) -> None:
    long = "x" * 600
    await company.create("custom.Vehicle", {"title": "Long", "secret": long})
    await apply(company, with_field(VEHICLE, name="secret", in_filter=True))
    await _fill(pool, company)
    where = json.dumps({"field": "secret", "op": "=", "value": long})
    found = await company.ok("GET", VEHICLES, params={"filters": where})
    assert [item["title"] for item in found["items"]] == ["Long"]
    copies = (await _entity(pool, company)).copies
    assert [copy.field for copy in copies if not copy.is_complete] == ["secret"]


async def test_every_way_to_write_keeps_the_copies(company: Company, pool: asyncpg.Pool) -> None:
    van = await company.create(
        "custom.Vehicle",
        {"title": "A", "price": "1.50", "bought": "2026-01-01", "kind": "Van", "plate": "P"},
    )
    path = f"{VEHICLES}/{van['id']}"
    body = {"version": van["version"], "price": "2.25", "bought": None}
    van = await company.ok("PATCH", path, json=body)
    edit = {"id": van["id"], "version": van["version"], "kind": "Car"}
    await company.ok("POST", f"{VEHICLES}/bulk", json={"mode": "update", "items": [edit]})
    van = await company.act("custom.Vehicle", await company.ok("GET", path), "submit")
    await company.act("custom.Vehicle", van, "cancel")
    assert await _differences(pool, company) == {}


async def test_a_long_fill_goes_on_where_it_stopped(
    company: Company, admin: asyncpg.Connection, pool: asyncpg.Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A job that began again after its portions would never finish a large entity."""
    for number in range(5):
        await company.create("custom.Vehicle", {"title": f"T{number}", "seats": number})
    await apply(company, FILTERED)
    monkeypatch.setattr("erp_core.custom_entities.upkeep.PORTION", 1)
    monkeypatch.setattr(jobs, "PORTIONS_PER_RUN", 2)
    ctx = DetachedContext(tenant_id=company.tenant_id, event_id=None, engine_pool=pool)
    entity = await _entity(pool, company)
    runs, after = 0, UUID(int=0)
    while not all(copy.is_complete for copy in (await _entity(pool, company)).copies):
        await admin.execute(
            "DELETE FROM queue.q_default WHERE message ->> 'handler' = $1"
            " AND message ->> 'tenant_id' = $2",
            FILL_JOB,
            str(company.tenant_id),
        )
        await jobs.fill_record_copies(ctx, str(entity.id), str(after))
        runs += 1
        following = await admin.fetchval(
            "SELECT message #>> '{payload,kwargs,after}' FROM queue.q_default"
            " WHERE message ->> 'handler' = $1 AND message ->> 'tenant_id' = $2",
            FILL_JOB,
            str(company.tenant_id),
        )
        if following is not None:
            assert UUID(following) > after
            after = UUID(following)
        assert runs <= 3
    assert runs == 3
    assert await _seats(company, 4) == ["T4"]


async def test_nobody_writes_a_copy_by_hand(company: Company, pool: asyncpg.Pool) -> None:
    async with engine_transaction_for_job(tenant_id=company.tenant_id, pool=pool) as tx:
        compiled, _ = await get_compiled_entity(
            tx, tenant_id=company.tenant_id, entity_key="custom.Vehicle"
        )
        table = entity_write_table(compiled)
        with pytest.raises(WriteError, match="is a copy"):
            await insert(tx.connection, table, {"name": "X", "text_1": "by hand"})
        with pytest.raises(WriteError, match="say which one"):
            Table("core.record", columns=["name", "custom"], register=False)
        row = await insert(tx.connection, table, {"name": "Y", "custom": '{"title": "Y"}'})
        for column in ("text_1", "number_1", "link_1"):
            with pytest.raises(WriteError, match="is a copy"):
                await update(tx.connection, table, row["id"], {column: None})


async def test_no_raw_write_gets_past_the_copies(company: Company, pool: asyncpg.Pool) -> None:
    await company.create("custom.Vehicle", {"title": "A"})
    async with engine_transaction_for_job(tenant_id=company.tenant_id, pool=pool) as tx:
        compiled, _ = await get_compiled_entity(
            tx, tenant_id=company.tenant_id, entity_key="custom.Vehicle"
        )
        table = entity_write_table(compiled)
        with pytest.raises(WriteError, match="takes no raw update"):
            await raw_write(
                tx.connection,
                table,
                "UPDATE core.record SET custom = '{}'"
                " WHERE tenant_id = $1 AND entity_id = $2 RETURNING *",
                company.tenant_id,
                (await _entity(pool, company)).id,
                op="update",
                pre_read={"docstatus": 0},
            )


async def _break_copies(admin: asyncpg.Connection, company: Company) -> None:
    """A statement past the write layer."""
    await admin.execute(
        'UPDATE core.record SET custom = custom || \'{"title": "Other"}\' WHERE tenant_id = $1',
        company.tenant_id,
    )


async def test_a_difference_is_found_and_repaired_at_night(
    company: Company, admin: asyncpg.Connection, pool: asyncpg.Pool
) -> None:
    await company.create("custom.Vehicle", {"title": "A"})
    await _break_copies(admin, company)
    assert await _differences(pool, company) == {"title": 1}
    async with engine_transaction_for_job(tenant_id=company.tenant_id, pool=pool) as tx:
        ctx = HandlerContext(company.tenant_id, None, tx.connection)
        report = await jobs.check_record_copies(ctx)
    assert report == {"different": ["custom.Vehicle.title"], "filling": ["custom.Vehicle"]}
    await _fill(pool, company)
    assert await _differences(pool, company) == {}


async def test_the_command_reports_and_repairs(company: Company, admin: asyncpg.Connection) -> None:
    await company.create("custom.Vehicle", {"title": "A"})
    slug = await admin.fetchval("SELECT slug FROM core.tenant WHERE id = $1", company.tenant_id)

    async def run(*options: str) -> Any:
        arguments = ["records", "check", "--tenant", slug, "--database-url", ADMIN_DSN, *options]
        return await asyncio.to_thread(CliRunner().invoke, cli, arguments)

    assert (await run()).exit_code == 0
    await _break_copies(admin, company)
    found = await run()
    assert found.exit_code == 1
    assert "custom.Vehicle: 1 record(s) with another title" in found.output
    assert (await run("--repair")).exit_code == 0
    assert (await run()).exit_code == 0
    assert (await run("--tenant", "nobody-here")).exit_code == 2


async def _command(company: Company, admin: asyncpg.Connection, *options: str) -> Any:
    slug = await admin.fetchval("SELECT slug FROM core.tenant WHERE id = $1", company.tenant_id)
    arguments = ["records", "check", "--tenant", slug, "--database-url", ADMIN_DSN, *options]
    return await asyncio.to_thread(CliRunner().invoke, cli, arguments)


async def test_a_duplicate_does_not_stop_the_repair(
    company: Company, admin: asyncpg.Connection, pool: asyncpg.Pool
) -> None:
    for plate in ("P-1", "P-2", "P-3"):
        await company.create("custom.Vehicle", {"title": plate, "plate": plate})
    # Past the write layer: P-2 is there twice, and the third changed.
    for title, plate in (("P-1", "P-2"), ("P-3", "P-4")):
        await admin.execute(
            "UPDATE core.record SET custom = custom || jsonb_build_object('plate', $3::text)"
            " WHERE tenant_id = $1 AND custom ->> 'title' = $2",
            company.tenant_id,
            title,
            plate,
        )
    done = await _command(company, admin, "--repair")
    assert done.exit_code == 1
    assert "another record has the same plate" in done.output

    async def titles(plate: str) -> list[str]:
        where = json.dumps({"field": "plate", "op": "=", "value": plate})
        found = await company.ok("GET", VEHICLES, params={"filters": where, "order_by": "title"})
        return [item["title"] for item in found["items"]]

    # Lists say what the records say, until somebody has corrected one of them.
    assert await titles("P-2") == ["P-1", "P-2"]
    assert await titles("P-4") == ["P-3"]
    assert (await _command(company, admin)).exit_code == 1
    where = json.dumps({"field": "title", "op": "=", "value": "P-1"})
    wrong = (await company.ok("GET", VEHICLES, params={"filters": where}))["items"][0]
    await company.ok(
        "PATCH", f"{VEHICLES}/{wrong['id']}", json={"version": wrong["version"], "plate": "P-1"}
    )
    assert (await _command(company, admin, "--repair")).exit_code == 0
    assert all(copy.is_complete for copy in (await _entity(pool, company)).copies)
    assert (await _command(company, admin)).exit_code == 0


async def test_a_value_in_a_column_no_field_has_is_found(
    company: Company, admin: asyncpg.Connection
) -> None:
    await company.create("custom.Vehicle", {"title": "A"})
    await admin.execute(
        "UPDATE core.record SET number_6 = 5 WHERE tenant_id = $1", company.tenant_id
    )
    found = await _command(company, admin)
    assert found.exit_code == 1
    assert "1 record(s) with a value in number_6, which no field has" in found.output
    assert (await _command(company, admin, "--repair")).exit_code == 0
    assert (await _command(company, admin)).exit_code == 0


# ---------------------------------------------------------------------------
# The order of a list
# ---------------------------------------------------------------------------
async def test_pages_in_the_order_of_a_copy(company: Company) -> None:
    """Every record once, those without a value last, whichever part a page ends in."""
    for title, price in (("A", "2"), ("B", None), ("C", "1"), ("D", None), ("E", "2"), ("F", "3")):
        await company.create("custom.Vehicle", {"title": title, "price": price})
    everything = await company.ok("GET", VEHICLES, params={"order_by": "price"})
    for order, first in (("price", ["C", "A", "E", "F"]), ("-price", ["F", "A", "E", "C"])):
        for size in (1, 2, 3, 4, 6):
            seen: list[str] = []
            cursor: dict[str, str] = {}
            while True:
                page = await company.ok(
                    "GET", VEHICLES, params={"order_by": order, "limit": size, **cursor}
                )
                seen += [item["title"] for item in page["items"]]
                if page["next_cursor"] is None:
                    break
                cursor = {"cursor": page["next_cursor"]}
            assert seen == [*first, "B", "D"], (order, size)
    assert len(everything["items"]) == 6


async def test_a_sorted_page_reads_the_index_and_no_more(
    company: Company, pool: asyncpg.Pool, admin: asyncpg.Connection
) -> None:
    """The plan of the statement that the list really sends."""
    van = await company.create("custom.Vehicle", {"title": "A", "price": "1"})
    entity = await _entity(pool, company)
    column = next(copy.column for copy in entity.copies if copy.field == "price")
    await admin.execute(
        "INSERT INTO core.record (id, tenant_id, entity_id, name, custom, "  # noqa: S608 a column of ours
        f"{column}) SELECT gen_random_uuid(), tenant_id, entity_id, 'N' || n,"
        " custom || jsonb_build_object('price', n::text), n"
        " FROM core.record, generate_series(2, 5000) n WHERE id = $1 AND tenant_id = $2",
        UUID(van["id"]),
        company.tenant_id,
    )
    await admin.execute("ANALYZE core.record")
    sent: list[tuple[str, tuple[Any, ...]]] = []
    fetch = TenantConnection.fetch

    async def remembering(self: TenantConnection, sql: str, *args: Any, **kwargs: Any) -> Any:
        if "order by" in sql.lower() and '"price"' in sql:
            sent.append((sql, args))
        return await fetch(self, sql, *args, **kwargs)

    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(TenantConnection, "fetch", remembering)
        for order in ("price", "-price"):
            page = await company.ok("GET", VEHICLES, params={"order_by": order, "limit": 20})
            cursor = page["next_cursor"]
            await company.ok(
                "GET", VEHICLES, params={"order_by": order, "limit": 20, "cursor": cursor}
            )
    assert len(sent) == 4
    for sql, args in sent:
        plan = json.loads(
            await admin.fetchval(f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) {sql}", *args)
        )[0]["Plan"]
        # The part without values is planned, but not read: there is no room for it.
        scans = [scan for scan in _scans(plan) if scan["Actual Loops"]]
        assert {scan["Node Type"] for scan in scans} <= {"Index Scan", "Index Only Scan"}, sql
        assert sum(scan["Actual Rows"] * scan["Actual Loops"] for scan in scans) < 60, sql


def _scans(plan: dict[str, Any]) -> Iterator[dict[str, Any]]:
    if plan.get("Relation Name", "").startswith("record_p"):
        yield plan
    for below in plan.get("Plans", []):
        yield from _scans(below)


def test_there_are_copies_for_every_kind() -> None:
    assert {kind: len(columns) for kind, columns in COPY_COLUMNS.items()} == {
        "text": 8,
        "number": 6,
        "date": 4,
        "moment": 2,
        "link": 8,
        "unique": 3,
    }


async def test_index_upkeep_leaves_the_shared_tables_alone(
    company: Company, admin: asyncpg.Connection
) -> None:
    """Their indexes come with the kernel's migration, for every company at once (ADR 0006)."""
    ours = (
        "SELECT count(*) FROM {} WHERE schema_name = 'core'"
        " AND (table_name LIKE 'record%' OR field_name = 'kind' AND tenant_id = $1)"
    )
    before = await admin.fetch(_RECORD_INDEXES)
    assert len(before) > 32
    assert all(row["indisvalid"] for row in before)

    proposing = admin.transaction()
    await proposing.start()
    try:
        await propose_custom_field_indexes(admin, 0)
        proposed = ours.format("core.custom_field_index_proposal")
        assert await admin.fetchval(proposed, company.tenant_id) == 0
    finally:
        await proposing.rollback()
    for table in ("record", "record_p00"):
        with pytest.raises(IndexManagementError, match="not an active entity table"):
            await ensure_custom_field_index(
                admin, "core", table, "kind", "select", company.tenant_id
            )
    await drop_orphan_custom_field_indexes(admin)
    await build_waiting_indexes(admin)

    assert await admin.fetchval(ours.format("core.managed_index"), company.tenant_id) == 0
    assert await admin.fetch(_RECORD_INDEXES) == before
