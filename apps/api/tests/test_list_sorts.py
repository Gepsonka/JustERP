"""Lists come in the order of an index, and the order people see is right (issue #481, ADR 0006).

Two halves. The plans: the default list of every entity reads its rows from the
default-sort index instead of sorting all the tenant's rows, whatever the
tables hold. The rows: every kind of sort gives one fixed order (NULLs last in
both directions, ties by id), and paging through it shows each row once.
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from erp_api.resource.read import list_documents
from erp_core.controllers import ControllerRegistry
from erp_core.db import close_pool, engine_transaction_for_job
from erp_core.engine import EngineHandle
from erp_core.hooks import HookRegistry
from erp_core.kernel.schema.names import bounded_identifier
from erp_core.metadata.compiler import get_compiled_entity, invalidate_all_cached
from erp_core.metadata.indexes import list_index_name
from erp_core.registries import EngineRegistries
from erp_core.services import get_service_registry
from erp_core.testing import LoggedQuery, index_plan, logged_queries
from scratch import delete_widget_rows, drop_widget, ensure_widget

ROOT = Path(__file__).resolve().parents[3]
SHIPPED_MODULES = {"core"} | {p.parent.name for p in (ROOT / "modules").glob("*/module.yaml")}
ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")
WIDGET = "t99.Widget"

pytestmark = pytest.mark.db


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
    yield
    await close_pool()


@pytest_asyncio.fixture
async def admin() -> AsyncIterator[asyncpg.Connection]:
    connection = await asyncpg.connect(ADMIN_DSN)
    try:
        yield connection
    finally:
        await connection.close()


@asynccontextmanager
async def _engine(tenant_id: UUID, *roles: str) -> AsyncIterator[EngineHandle]:
    async with engine_transaction_for_job(tenant_id=tenant_id) as tx:
        yield EngineHandle(
            tx=tx,
            registries=EngineRegistries(
                controllers=ControllerRegistry(),
                hooks=HookRegistry(),
                services=get_service_registry(),
            ),
            tenant_id=tenant_id,
            user_id=uuid.uuid4(),
            roles=roles or ("Tenant Admin",),
        )


async def _page(
    engine: EngineHandle, entity: str, *, limit: int = 20, **params: Any
) -> tuple[dict[str, Any], LoggedQuery]:
    """One page, and the query that read it."""
    arguments: dict[str, Any] = {"filters": None, "fields": None, "order_by": None, "cursor": None}
    async with logged_queries(engine.tx.connection) as queries:
        page = await list_documents(engine, entity, limit=limit, **{**arguments, **params})
    [query] = [query for query in queries if " ORDER BY " in query.sql and " LIMIT $" in query.sql]
    return page, query


def _step_names(plan: list[dict[str, Any]]) -> list[str]:
    return [step["Node Type"] for step in plan]


# ---------------------------------------------------------------------------
# Plans
# ---------------------------------------------------------------------------


#: Entities without a list: one user's settings, served by routes of their own.
UNLISTED = {"core.UserViewSettings"}


async def _listed_entities(admin: asyncpg.Connection) -> dict[str, tuple[str, tuple[str, ...]]]:
    """Every shipped entity: its table, and the roles that may read all its documents."""
    rows = await admin.fetch(
        "SELECT e.key, e.table_name, array_remove(array_agg(p.role), NULL) AS roles"
        " FROM meta.entity e"
        " LEFT JOIN meta.permission p ON p.is_active AND p.can_read AND NOT p.if_owner"
        # Rows of a child type are readable through their parent, so any role may do.
        " AND (p.entity_key = e.key OR e.is_child)"
        " WHERE e.is_active AND e.module = ANY($1) GROUP BY e.key, e.table_name",
        list(SHIPPED_MODULES),
    )
    return {
        row["key"]: (row["table_name"], tuple(sorted(set(row["roles"]))))
        for row in rows
        if row["key"] not in UNLISTED
    }


async def test_the_default_list_of_every_entity_reads_its_index(admin: asyncpg.Connection) -> None:
    entities = await _listed_entities(admin)
    installed = await admin.fetchval("SELECT count(*) FROM meta.installed_module")
    assert installed > 1, "without the modules this test would only see the kernel"
    wrong: dict[str, Any] = {}
    tenant_id = uuid.uuid4()
    for entity, (table, roles) in sorted(entities.items()):
        async with _engine(tenant_id, *roles) as engine:
            _, query = await _page(engine, entity)
            plan = await index_plan(engine.tx.connection.unscoped, query)
        name = table.split(".")[1]
        # Rows of a child type also look up their parent, by the parent's own index.
        reads = [step.get("Index Name") for step in plan if step.get("Relation Name") == name]
        sorts = [step for step in _step_names(plan) if "Sort" in step]
        if sorts or reads != [bounded_identifier(f"ix_{name}_tenant_id_modified")]:
            wrong[entity] = (_step_names(plan), reads)
    assert not wrong


@asynccontextmanager
async def _rolled_back(connection: Any) -> AsyncIterator[None]:
    savepoint = connection.transaction()
    await savepoint.start()
    try:
        yield
    finally:
        await savepoint.rollback()


async def test_the_lists_of_a_status_and_of_own_documents_read_their_index(
    admin: asyncpg.Connection,
) -> None:
    """Else a page of long-unchanged documents reads all the tenant's rows (issue #499)."""
    entities = await _listed_entities(admin)
    with_owners = await admin.fetch(
        "SELECT DISTINCT p.entity_key FROM meta.permission p"
        " JOIN meta.entity e ON e.key = p.entity_key AND e.is_active AND NOT e.is_child"
        " WHERE p.is_active AND p.if_owner AND e.module = ANY($1)",
        list(SHIPPED_MODULES),
    )
    with_status = await admin.fetch(
        "SELECT f.entity_key, f.options #>> '{choices,0}' AS choice"
        " FROM meta.field f JOIN meta.entity e ON e.key = f.entity_key"
        " WHERE f.fieldname = 'status' AND f.fieldtype = 'select' AND f.in_filter AND f.is_active"
        " AND e.is_active AND NOT e.is_child AND e.module = ANY($1)",
        list(SHIPPED_MODULES),
    )
    assert len(with_owners) > 10
    assert len(with_status) > 10
    lists = [
        (row["entity_key"], "owner_id", entities[row["entity_key"]][1], str(uuid.uuid4()))
        for row in with_owners
    ] + [
        (row["entity_key"], "status", entities[row["entity_key"]][1], row["choice"])
        for row in with_status
    ]
    # A role that reads its own documents only: the engine adds the filter.
    lists.append(("reporting.ReportRun", "owner_id", ("Sales User",), None))
    wrong: dict[str, Any] = {}
    tenant_id = uuid.uuid4()
    for entity, column, roles, value in lists:
        filters = value and json.dumps({"field": column, "op": "=", "value": value})
        async with _engine(tenant_id, *roles) as engine:
            _, query = await _page(engine, entity, filters=filters)
            schema, table = entities[entity][0].split(".")
            connection = engine.tx.connection.unscoped
            async with _rolled_back(connection):
                # It gives the order too. Which of the two is cheaper depends on their sizes,
                # so on the rows other suites left or deleted (issue #606).
                general = bounded_identifier(f"ix_{table}_tenant_id_modified")
                await connection.execute(f'DROP INDEX "{schema}"."{general}"')
                plan = await index_plan(connection, query)
        reads = [step.get("Index Name") for step in plan]
        if _step_names(plan) != ["Limit", "Index Scan"] or reads[1] != list_index_name(
            table, column
        ):
            wrong[f"{entity} {column}"] = (_step_names(plan), reads)
    assert not wrong


def _table_nodes(node: Any) -> Iterator[dict[str, Any]]:
    if isinstance(node, dict):
        if isinstance(node.get("table"), dict):
            yield node["table"]
        node = list(node.values())
    if isinstance(node, list):
        for item in node:
            yield from _table_nodes(item)


async def test_the_sort_a_list_view_opens_with_reads_an_index(admin: asyncpg.Connection) -> None:
    """The web app sends the sort of the entity's list view, not the default one."""
    checked, wrong = set(), {}
    tenant_id = uuid.uuid4()
    for entity, (_, roles) in sorted((await _listed_entities(admin)).items()):
        async with _engine(tenant_id, *roles) as engine:
            compiled, _ = await get_compiled_entity(
                engine.tx, tenant_id=tenant_id, entity_key=entity
            )
            for node in _table_nodes(compiled.model_dump()["views"]):
                field = node.get("default_sort_field")
                if not field:
                    continue
                order_by = f"{'-' if node.get('default_sort_direction') == 'desc' else ''}{field}"
                _, query = await _page(engine, entity, order_by=order_by)
                plan = await index_plan(engine.tx.connection.unscoped, query)
                checked.add((entity, order_by))
                if "Sort" in _step_names(plan):
                    wrong[entity] = (order_by, _step_names(plan))
    assert checked
    assert not wrong


# ---------------------------------------------------------------------------
# Rows
# ---------------------------------------------------------------------------

_BASE = datetime(2026, 1, 1, tzinfo=UTC)


@pytest_asyncio.fixture
async def widgets(admin: asyncpg.Connection) -> AsyncIterator[tuple[UUID, list[dict[str, Any]]]]:
    """Twelve widgets with ties in every column and NULLs in the optional ones."""
    tenant_id = uuid.uuid4()
    await ensure_widget(admin)
    invalidate_all_cached()
    rows = [
        {
            "id": uuid.uuid4(),
            "name": f"W-{number:02d}",
            "widget_name": f"Widget {number % 5}",
            "phone": None if number % 3 == 0 else f"+36-{number % 4}",
            "status": ("Lead", "Active", "Inactive")[number % 3],
            "created_at": _BASE + timedelta(days=number % 6),
            "modified_at": _BASE + timedelta(hours=number % 4),
        }
        for number in range(12)
    ]
    try:
        await admin.execute(
            "INSERT INTO core.tenant (id, name, slug) VALUES ($1, 'Sorts481', $2)",
            tenant_id,
            f"sorts481-{tenant_id.hex[:12]}",
        )
        await admin.executemany(
            "INSERT INTO t99.widget (tenant_id, id, name, widget_name, phone, status,"
            " created_at, modified_at) VALUES ($1, $2, $3, $4, $5, $6, $7, $8)",
            [(tenant_id, *row.values()) for row in rows],
        )
        yield tenant_id, rows
    finally:
        await admin.execute("DELETE FROM meta.customization WHERE tenant_id = $1", tenant_id)
        await delete_widget_rows(admin, tenant_id)
        await drop_widget(admin)
        await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
        await admin.execute("DELETE FROM audit.change_log WHERE tenant_id = $1", tenant_id)
        invalidate_all_cached()


def _in_order(rows: list[dict[str, Any]], order_by: str | None) -> list[str]:
    """The ids as a list shows them: by value, NULLs last, ties by id."""
    column = (order_by or "-modified_at").removeprefix("-")
    by_id = sorted(rows, key=lambda row: row["id"].bytes)
    filled = [row for row in by_id if row[column] is not None]
    # Reversing a stable sort would also reverse the ties; ``reverse`` keeps them.
    filled.sort(key=lambda row: row[column], reverse=(order_by or "-").startswith("-"))
    return [str(row["id"]) for row in filled + [row for row in by_id if row[column] is None]]


async def _walk(engine: EngineHandle, order_by: str | None, *, limit: int) -> list[str]:
    seen: list[str] = []
    cursor = None
    for _ in range(20):
        page, _ = await _page(engine, WIDGET, order_by=order_by, limit=limit, cursor=cursor)
        seen += [item["id"] for item in page["items"]]
        cursor = page["next_cursor"]
        if cursor is None:
            return seen
    raise AssertionError(f"paging by {order_by} does not end")


SORTED_COLUMNS = ("modified_at", "created_at", "name", "id", "widget_name", "status", "phone")


@pytest.mark.parametrize("limit", [1, 5, 50])
async def test_every_sort_shows_each_row_once_in_order(
    widgets: tuple[UUID, list[dict[str, Any]]], limit: int
) -> None:
    tenant_id, rows = widgets
    async with _engine(tenant_id) as engine:
        for order_by in (None, *(f"{sign}{name}" for name in SORTED_COLUMNS for sign in ("", "-"))):
            assert await _walk(engine, order_by, limit=limit) == _in_order(rows, order_by), order_by


@pytest.mark.parametrize("order_by", ["phone", "-phone"])
async def test_a_field_a_tenant_requires_may_still_be_empty_in_old_rows(
    admin: asyncpg.Connection, widgets: tuple[UUID, list[dict[str, Any]]], order_by: str
) -> None:
    """The table decides whether NULLs are expected: the metadata would lose rows here."""
    tenant_id, rows = widgets
    await admin.execute(
        "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
        " VALUES ($1, $2, 'property_override', $3::jsonb)",
        tenant_id,
        WIDGET,
        json.dumps({"field": "phone", "property": "required", "value": True}),
    )
    async with _engine(tenant_id) as engine:
        compiled, _ = await get_compiled_entity(engine.tx, tenant_id=tenant_id, entity_key=WIDGET)
        assert next(field for field in compiled.fields if field.name == "phone").required
        assert await _walk(engine, order_by, limit=2) == _in_order(rows, order_by)


@pytest.mark.parametrize("sign", ["", "-"])
async def test_documents_without_a_link_come_last_in_a_sort_by_the_linked_document(
    admin: asyncpg.Connection, widgets: tuple[UUID, list[dict[str, Any]]], sign: str
) -> None:
    """The linked name is never empty in its own table, but the link can be."""
    tenant_id, rows = widgets
    await admin.execute(
        "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
        " VALUES ($1, $2, 'custom_field', $3::jsonb)",
        tenant_id,
        WIDGET,
        json.dumps({"name": "part_of", "type": "link", "label": "Part of", "target": WIDGET}),
    )
    unlinked, *linked = rows
    for number, row in enumerate(linked):
        target = rows[number % 3]
        row["part_of.name"] = target["name"]
        await admin.execute(
            "UPDATE t99.widget SET custom = $2::jsonb WHERE id = $1",
            row["id"],
            json.dumps({"part_of": str(target["id"])}),
        )
    unlinked["part_of.name"] = None
    order_by = f"{sign}part_of.name"
    async with _engine(tenant_id) as engine:
        for limit in (1, 5, 50):
            assert await _walk(engine, order_by, limit=limit) == _in_order(rows, order_by), limit


async def test_the_next_page_starts_at_the_cursor(
    widgets: tuple[UUID, list[dict[str, Any]]],
) -> None:
    """Not at the first row of the list: a deep page would read all the pages before it."""
    tenant_id, _ = widgets
    async with _engine(tenant_id) as engine:
        first, _ = await _page(engine, WIDGET, limit=5)
        _, query = await _page(engine, WIDGET, limit=5, cursor=first["next_cursor"])
        plan = await index_plan(engine.tx.connection.unscoped, query)
    assert _step_names(plan) == ["Limit", "Index Scan"]
    assert "modified_at <=" in plan[-1]["Index Cond"]
