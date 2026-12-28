"""An access rule can have any size; only the filters that people send are limited (issue #602)."""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from erp_api.resource.aggregate import aggregate_documents
from erp_api.resource.read import list_documents, read_document, search_documents
from erp_core import errors
from erp_core.controllers import ControllerRegistry
from erp_core.db import close_pool, engine_transaction_for_job
from erp_core.engine import EngineHandle
from erp_core.filters import MAX_CONDITIONS, MAX_DEPTH, MAX_IN_VALUES
from erp_core.hooks import HookRegistry
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.registries import EngineRegistries
from erp_core.services import get_service_registry
from scratch import drop_widget, ensure_widget

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")
WIDGET = "t99.Widget"
ALL, OWN = "T602 all", "T602 own"
ME = uuid.uuid4()
#: One more than a filter may name.
MANY = MAX_IN_VALUES + 1

pytestmark = pytest.mark.db


@pytest_asyncio.fixture
async def admin() -> AsyncIterator[asyncpg.Connection]:
    connection = await asyncpg.connect(ADMIN_DSN)
    try:
        yield connection
    finally:
        await connection.close()
        await close_pool()


@pytest_asyncio.fixture
async def tenant_id(admin: asyncpg.Connection) -> AsyncIterator[UUID]:
    """A company with a few more widgets than a filter may name; two are mine."""
    tenant = uuid.uuid4()
    await ensure_widget(admin)
    try:
        await admin.execute(
            "insert into core.tenant (id, name, slug) values ($1, 'Large602', $2)",
            tenant,
            f"large602-{tenant.hex[:12]}",
        )
        await admin.execute('insert into core."user" (id) values ($1)', ME)
        await admin.executemany(
            "insert into meta.permission (entity_key, role, permlevel, module, can_read, if_owner)"
            " values ($1, $2, 0, 't99', true, $3)",
            [(WIDGET, ALL, False), (WIDGET, OWN, True)],
        )
        await admin.executemany(
            "insert into t99.widget (tenant_id, id, name, widget_name, status, owner_id)"
            " values ($1, $2, $3, $3, $4, $5)",
            [
                (
                    tenant,
                    uuid.uuid4(),
                    f"W-{number:03d}",
                    "Active" if number % 2 else "Lead",
                    ME if number >= MANY + 5 else uuid.uuid4(),
                )
                for number in range(MANY + 7)
            ],
        )
        invalidate_all_cached()
        yield tenant
    finally:
        for table in ("core.doc_share", "core.user_permission", "audit.change_log"):
            await admin.execute(f"delete from {table} where tenant_id = $1", tenant)  # noqa: S608 fixed names
        await admin.execute("delete from meta.record_rule where entity_key = $1", WIDGET)
        await drop_widget(admin)
        await admin.execute("delete from core.tenant where id = $1", tenant)
        await admin.execute('delete from core."user" where id = $1', ME)
        invalidate_all_cached()


@asynccontextmanager
async def _engine(tenant: UUID, role: str) -> AsyncIterator[EngineHandle]:
    async with engine_transaction_for_job(tenant_id=tenant) as tx:
        yield EngineHandle(
            tx=tx,
            registries=EngineRegistries(
                controllers=ControllerRegistry(),
                hooks=HookRegistry(),
                services=get_service_registry(),
            ),
            tenant_id=tenant,
            user_id=ME,
            roles=(role,),
        )


async def _named(engine: EngineHandle, node: Any = None, **more: Any) -> set[str]:
    """The names of all widgets in the list, read like an export does."""
    page = await list_documents(
        engine,
        WIDGET,
        filters=None if node is None else json.dumps(node),
        **{
            "fields": None,
            "order_by": None,
            "limit": 1000,
            "cursor": None,
            "max_limit": 1000,
            **more,
        },
    )
    return {item["name"] for item in page["items"]}


async def _first(admin: asyncpg.Connection, tenant: UUID, count: int) -> list[asyncpg.Record]:
    rows: list[asyncpg.Record] = await admin.fetch(
        "select id, name from t99.widget where tenant_id = $1 order by name limit $2", tenant, count
    )
    return rows


async def _add_rule(admin: asyncpg.Connection, *rules: dict[str, Any]) -> None:
    await admin.executemany(
        "insert into meta.record_rule (entity_key, module, roles, apply_to, filter, is_active)"
        " values ($1, 't99', $2, '{read}', $3::jsonb, true)",
        [(WIDGET, [ALL, OWN], json.dumps(rule)) for rule in rules],
    )
    invalidate_all_cached()


async def _share(admin: asyncpg.Connection, tenant: UUID, documents: Sequence[UUID]) -> None:
    await admin.executemany(
        "insert into core.doc_share (tenant_id, entity_key, document_id, shared_with_user_id)"
        " values ($1, $2, $3, $4)",
        [(tenant, WIDGET, document, ME) for document in documents],
    )


def _is(name: str, op: str, value: Any) -> dict[str, Any]:
    return {"field": name, "op": op, "value": value}


async def test_somebody_with_many_shares_sees_them_everywhere(
    admin: asyncpg.Connection, tenant_id: UUID
) -> None:
    shared = await _first(admin, tenant_id, MANY)
    await _share(admin, tenant_id, [row["id"] for row in shared])
    mine = {f"W-{MANY + 5:03d}", f"W-{MANY + 6:03d}"}
    names = {row["name"] for row in shared} | mine
    async with _engine(tenant_id, OWN) as engine:
        assert await _named(engine) == names
        # In parts, and by a sort that reads the list as one.
        assert len(await _named(engine, limit=200)) == 200
        assert await _named(engine, order_by="name", limit=3) == {"W-000", "W-001", "W-002"}
        assert await _named(engine, _is("status", "in", ["Active", "Old"])) == {
            name for name in names if int(name[2:]) % 2
        }
        found = await search_documents(engine, WIDGET, q="W-50", limit=50)
        assert {item["name"] for item in found["items"]} == {n for n in names if "W-50" in n}
        totals = await aggregate_documents(engine, WIDGET, group_by="status")
        assert sum(group["value"] for group in totals["groups"]) == len(names)
        one = await read_document(engine, WIDGET, shared[-1]["id"])
        assert one["name"] == shared[-1]["name"]
        [hidden] = await admin.fetch(
            "select id from t99.widget where tenant_id = $1 and name = $2",
            tenant_id,
            f"W-{MANY:03d}",
        )
        with pytest.raises(errors.NotFound):
            await read_document(engine, WIDGET, hidden["id"])


async def test_somebody_can_be_limited_to_many_documents(
    admin: asyncpg.Connection, tenant_id: UUID
) -> None:
    allowed = await _first(admin, tenant_id, MANY)
    await admin.executemany(
        "insert into core.user_permission (tenant_id, user_id, entity_key, value)"
        " values ($1, $2, $3, $4)",
        [(tenant_id, ME, WIDGET, row["id"]) for row in allowed],
    )
    async with _engine(tenant_id, ALL) as engine:
        assert await _named(engine) == {row["name"] for row in allowed}


@pytest.mark.parametrize("op", ["in", "not_in"])
async def test_a_record_rule_can_name_many_values(
    admin: asyncpg.Connection, tenant_id: UUID, op: str
) -> None:
    named = {row["name"] for row in await _first(admin, tenant_id, MANY)}
    await _add_rule(admin, _is("name", op, sorted(named)))
    async with _engine(tenant_id, ALL) as engine:
        assert await _named(engine) == (
            named if op == "in" else {f"W-{number:03d}" for number in range(MANY, MANY + 7)}
        )


async def test_rules_that_fit_a_filter_one_by_one_fit_together(
    admin: asyncpg.Connection, tenant_id: UUID
) -> None:
    """The engine puts them and the shares together, which is deeper and longer than each."""
    deep = _is("status", "=", "Lead")
    for level in range(MAX_DEPTH):
        deep = {"or" if level % 2 else "and": [deep]}
    long = {"or": [_is("name", "=", f"W-{number:03d}") for number in range(MAX_CONDITIONS)]}
    await _add_rule(admin, deep, long, long)
    await _share(admin, tenant_id, [row["id"] for row in await _first(admin, tenant_id, 2)])
    async with _engine(tenant_id, ALL) as engine:
        evens = {f"W-{number:03d}" for number in range(0, MAX_CONDITIONS, 2)}
        assert await _named(engine) == evens | {"W-001"}


async def test_a_filter_that_somebody_sends_stays_limited(tenant_id: UUID) -> None:
    async with _engine(tenant_id, ALL) as engine:
        for node in (
            _is("name", "in", [f"W-{number}" for number in range(MANY)]),
            {"or": [_is("name", "=", "W-001")] * (MAX_CONDITIONS + 1)},
        ):
            with pytest.raises(errors.ValidationError, match="at most"):
                await _named(engine, node)
