"""Naming allocation against the real database (issue #27).

Covers what pure unit tests cannot: 50 concurrent creates of one series give
50 distinct names with ``counter == count``; ``gap_free`` mode with a
rollback in the middle yields no gap while default mode burns the number;
the counter restarts when the year rolls over; and a tenant ``naming``
override applies only to its own tenant.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import asyncpg
import pytest
from erp_core import errors
from erp_core import naming as naming_module
from erp_core.db import close_pool, engine_transaction_for, get_pool
from erp_core.metadata import compiler as compiler_module
from erp_core.metadata.compiler import get_compiled_entity

ADMIN_DSN = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
)

pytestmark = pytest.mark.db


def _make_member_arguments() -> tuple[UUID, UUID, str]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    handle = f"nam{tenant_id.hex[:10]}"
    return tenant_id, user_id, handle


async def _make_member(admin: asyncpg.Connection) -> tuple[UUID, UUID]:
    tenant_id, user_id, handle = _make_member_arguments()
    await admin.execute(
        "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
        user_id,
        f"{handle}@example.com",
    )
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Naming {handle}",
        f"naming-{tenant_id.hex[:12]}",
    )
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)',
        user_id,
        tenant_id,
    )
    role_id = uuid.uuid4()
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
    await admin.execute("DELETE FROM core.naming_counter WHERE tenant_id = $1", tenant_id)
    await admin.execute("DELETE FROM meta.customization WHERE tenant_id = $1", tenant_id)
    await admin.execute("DELETE FROM events.outbox WHERE tenant_id = $1", tenant_id)
    await admin.execute("DELETE FROM audit.change_log WHERE tenant_id = $1", tenant_id)
    await admin.execute("DELETE FROM core.user_role WHERE tenant_id = $1", tenant_id)
    await admin.execute("DELETE FROM core.role WHERE tenant_id = $1", tenant_id)
    await admin.execute('DELETE FROM core."user" WHERE id = $1', user_id)
    await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
    await admin.execute("DELETE FROM auth.users WHERE id = $1", user_id)
    compiler_module.invalidate_all_cached()


@pytest.fixture
async def member() -> AsyncIterator[tuple[UUID, UUID]]:
    admin = await asyncpg.connect(ADMIN_DSN)
    tenant_id, user_id = await _make_member(admin)
    try:
        yield tenant_id, user_id
    finally:
        await _cleanup_member(admin, tenant_id, user_id)
        await admin.close()
        await close_pool()


@pytest.fixture
async def members() -> AsyncIterator[tuple[tuple[UUID, UUID], tuple[UUID, UUID]]]:
    admin = await asyncpg.connect(ADMIN_DSN)
    first = await _make_member(admin)
    second = await _make_member(admin)
    try:
        yield first, second
    finally:
        for tenant_id, user_id in (first, second):
            await _cleanup_member(admin, tenant_id, user_id)
        await admin.close()
        await close_pool()


async def _last_value(admin: asyncpg.Connection, tenant_id: UUID, key: str) -> int:
    value = await admin.fetchval(
        "SELECT last_value FROM core.naming_counter WHERE tenant_id = $1 AND series_key = $2",
        tenant_id,
        key,
    )
    assert value is not None
    return int(value)


async def test_concurrent_default_allocations_are_distinct_and_sequential(
    member: tuple[UUID, UUID],
) -> None:
    tenant_id, _ = member
    pool = await get_pool()
    names = await asyncio.gather(
        *(
            naming_module.allocate_name(None, tenant_id=tenant_id, series="LOAD-.#####", pool=pool)
            for _ in range(50)
        )
    )
    assert len(set(names)) == 50
    numbers = sorted(int(name.removeprefix("LOAD-")) for name in names)
    assert numbers == list(range(1, 51))
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        assert await _last_value(admin, tenant_id, "LOAD-") == 50
    finally:
        await admin.close()


async def test_default_allocation_uses_its_own_pool() -> None:
    """The allocator must never share the request pool (issue #27 review).

    Every create holds a request connection while allocating a name; sharing
    one pool of 10 would deadlock 10 concurrent creates waiting on an 11th
    connection.
    """
    from erp_core.db import close_pool, get_naming_pool, get_pool

    try:
        assert await get_naming_pool() is not await get_pool()
    finally:
        await close_pool()


async def test_concurrent_requests_never_starve_the_allocator(
    member: tuple[UUID, UUID],
) -> None:
    """30 request transactions (each holding its connection) allocate names.

    The request pool holds 10 connections, so at least 20 of these
    transactions are waiting for a connection while the first 10 allocate.
    With a shared pool this deadlocks until the allocation timeout; with the
    dedicated naming pool everything completes in a few seconds.
    """
    tenant_id, user_id = member

    async def _create_one(index: int) -> str:
        async with engine_transaction_for(user_id=str(user_id), tenant_id=str(tenant_id)):
            return await naming_module.allocate_name(
                None, tenant_id=tenant_id, series=f"STARVE-{index % 3}-.#####"
            )

    names = await asyncio.wait_for(asyncio.gather(*(_create_one(index) for index in range(30))), 30)
    assert len(set(names)) == 30


async def test_gap_free_rollback_burns_no_number(member: tuple[UUID, UUID]) -> None:
    tenant_id, user_id = member

    async with engine_transaction_for(user_id=str(user_id), tenant_id=str(tenant_id)) as first:
        name1 = await naming_module.allocate_name(
            first.connection, tenant_id=tenant_id, series="GF-.#####", gap_free=True
        )
    assert name1 == "GF-00001"

    class _Rollback(Exception):
        pass

    with pytest.raises(_Rollback):
        async with engine_transaction_for(user_id=str(user_id), tenant_id=str(tenant_id)) as doomed:
            doomed_name = await naming_module.allocate_name(
                doomed.connection, tenant_id=tenant_id, series="GF-.#####", gap_free=True
            )
            assert doomed_name == "GF-00002"
            raise _Rollback

    async with engine_transaction_for(user_id=str(user_id), tenant_id=str(tenant_id)) as third:
        name3 = await naming_module.allocate_name(
            third.connection, tenant_id=tenant_id, series="GF-.#####", gap_free=True
        )
    assert name3 == "GF-00002"


async def test_gap_free_requires_the_request_connection(
    member: tuple[UUID, UUID],
) -> None:
    tenant_id, _ = member
    with pytest.raises(errors.IntegrationError):
        await naming_module.allocate_name(
            None, tenant_id=tenant_id, series="GF-.#####", gap_free=True
        )


async def test_default_mode_rollback_burns_the_number(
    member: tuple[UUID, UUID],
) -> None:
    tenant_id, user_id = member
    pool = await get_pool()
    first = await naming_module.allocate_name(
        None, tenant_id=tenant_id, series="BURN-.#####", pool=pool
    )
    assert first == "BURN-00001"

    class _Rollback(Exception):
        pass

    with pytest.raises(_Rollback):
        async with engine_transaction_for(user_id=str(user_id), tenant_id=str(tenant_id)):
            burned = await naming_module.allocate_name(
                None, tenant_id=tenant_id, series="BURN-.#####", pool=pool
            )
            assert burned == "BURN-00002"
            raise _Rollback

    second = await naming_module.allocate_name(
        None, tenant_id=tenant_id, series="BURN-.#####", pool=pool
    )
    # The default mode commits the counter in its own short transaction, so the
    # rolled-back request still burns its number (gaps allowed, ARCH §24).
    assert second == "BURN-00003"


def _patch_year(monkeypatch: pytest.MonkeyPatch, year: int) -> None:
    monkeypatch.setattr(naming_module, "_utcnow", lambda: datetime(year, 6, 15, tzinfo=UTC))


async def test_counter_restarts_on_year_rollover(
    member: tuple[UUID, UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant_id, _ = member
    pool = await get_pool()
    _patch_year(monkeypatch, 2025)
    assert (
        await naming_module.allocate_name(
            None, tenant_id=tenant_id, series="SO-.YYYY.-.#####", pool=pool
        )
        == "SO-2025-00001"
    )
    _patch_year(monkeypatch, 2026)
    assert (
        await naming_module.allocate_name(
            None, tenant_id=tenant_id, series="SO-.YYYY.-.#####", pool=pool
        )
        == "SO-2026-00001"
    )
    assert (
        await naming_module.allocate_name(
            None, tenant_id=tenant_id, series="SO-.YYYY.-.#####", pool=pool
        )
        == "SO-2026-00002"
    )


async def test_sql_characters_allocate_safely(member: tuple[UUID, UUID]) -> None:
    tenant_id, _ = member
    pool = await get_pool()
    name = await naming_module.allocate_name(
        None, tenant_id=tenant_id, series="'; DROP TABLE--.#####", pool=pool
    )
    assert name == "'; DROP TABLE--00001"


def _entity_row(
    entity_key: str = "Sales Order",
    naming_rule: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "key": entity_key,
        "module": "selling",
        "table_name": "sales_orders",
        "label": "Sales Order",
        "is_child": False,
        "is_submittable": False,
        "naming_rule": naming_rule or {"series": "BASE-.#####"},
        "title_field": "customer",
        "search_fields": ["customer"],
        "track_changes": True,
        "definition": {},
        "is_active": True,
    }


def _field_row(name: str = "customer") -> dict[str, Any]:
    return {
        "entity_key": "Sales Order",
        "fieldname": name,
        "module": "selling",
        "fieldtype": "data",
        "label": name.title(),
        "storage": "column",
        "options": None,
        "required": False,
        "read_only": False,
        "unique_field": False,
        "default_val": None,
        "depends_on": None,
        "permlevel": 0,
        "in_list_view": False,
        "in_filter": False,
    }


async def _seed_naming_entity(admin: asyncpg.Connection) -> str:
    """An isolated entity with a base series; returns its key."""
    entity_key = f"test.NamingWidget{uuid.uuid4().hex[:10]}"
    await admin.execute(
        "INSERT INTO meta.entity (key, module, table_name, label, naming_rule)"
        " VALUES ($1, $2, $3, $4, $5::jsonb)",
        entity_key,
        "test",
        f"test.naming_widget_{uuid.uuid4().hex[:8]}",
        "Naming Widget",
        json.dumps({"series": "BASE-.#####"}),
    )
    await admin.execute(
        "INSERT INTO meta.field (entity_key, fieldname, module, fieldtype, label)"
        " VALUES ($1, $2, $3, $4, $5)",
        entity_key,
        "customer",
        "test",
        "data",
        "Customer",
    )
    return entity_key


async def _drop_naming_entity(admin: asyncpg.Connection, entity_key: str) -> None:
    await admin.execute("DELETE FROM meta.customization WHERE target = $1", entity_key)
    await admin.execute("DELETE FROM meta.field WHERE entity_key = $1", entity_key)
    await admin.execute("DELETE FROM meta.entity WHERE key = $1", entity_key)


async def test_naming_override_applies_only_to_its_tenant(
    members: tuple[tuple[UUID, UUID], tuple[UUID, UUID]],
) -> None:
    (tenant_a, user_a), (tenant_b, user_b) = members
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        entity_key = await _seed_naming_entity(admin)
        try:
            payload = {"series": "TENANT-.YY.-.###", "gap_free": True}
            await admin.execute(
                "INSERT INTO meta.customization "
                "(tenant_id, target, kind, payload, created_by) "
                "VALUES ($1, $2, 'naming_override', $3::jsonb, $4)",
                tenant_a,
                entity_key,
                json.dumps(payload),
                user_a,
            )
            compiler_module.invalidate_all_cached()
            async with engine_transaction_for(
                user_id=str(user_a), tenant_id=str(tenant_a)
            ) as engine_a:
                compiled_a, _ = await get_compiled_entity(
                    engine_a, tenant_id=tenant_a, entity_key=entity_key
                )
            async with engine_transaction_for(
                user_id=str(user_b), tenant_id=str(tenant_b)
            ) as engine_b:
                compiled_b, _ = await get_compiled_entity(
                    engine_b, tenant_id=tenant_b, entity_key=entity_key
                )
            assert compiled_a.naming == {"series": "TENANT-.YY.-.###", "gap_free": True}
            assert compiled_b.naming == {"series": "BASE-.#####", "gap_free": False}
        finally:
            await _drop_naming_entity(admin, entity_key)
    finally:
        await admin.close()


async def test_invalid_naming_override_fails_compile(
    members: tuple[tuple[UUID, UUID], tuple[UUID, UUID]],
) -> None:
    (tenant_a, user_a), _ = members
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        entity_key = await _seed_naming_entity(admin)
        try:
            await admin.execute(
                "INSERT INTO meta.customization "
                "(tenant_id, target, kind, payload, created_by) "
                "VALUES ($1, $2, 'naming_override', $3::jsonb, $4)",
                tenant_a,
                entity_key,
                json.dumps({"series": "NO-COUNTER-HERE"}),
                user_a,
            )
            compiler_module.invalidate_all_cached()
            async with engine_transaction_for(
                user_id=str(user_a), tenant_id=str(tenant_a)
            ) as engine_a:
                with pytest.raises(errors.ValidationError, match="naming_override"):
                    await get_compiled_entity(engine_a, tenant_id=tenant_a, entity_key=entity_key)
        finally:
            await _drop_naming_entity(admin, entity_key)
    finally:
        await admin.close()


def test_unknown_field_in_series_fails_compile() -> None:
    with pytest.raises(errors.ValidationError, match="ghost"):
        compiler_module.compile_entity_document(
            entity=_entity_row(naming_rule={"series": "SO-{ghost}-.#####"}),
            fields=[_field_row("customer")],
            entity_patches=[],
            customizations=[],
            views=[],
            version=3,
        )


def test_field_reference_flows_into_compiled_naming() -> None:
    doc = compiler_module.compile_entity_document(
        entity=_entity_row(naming_rule={"series": "SO-{customer}-.#####"}),
        fields=[_field_row("customer")],
        entity_patches=[],
        customizations=[],
        views=[],
        version=3,
    )
    assert doc.naming is not None
    series = doc.naming["series"]
    assert isinstance(series, str)
    rendered = naming_module.render_series(series, 1, year=2026, fields={"customer": "ACME"})
    assert rendered == "SO-ACME-00001"
    assert re.fullmatch(r"SO-ACME-00001", rendered)


async def test_field_reference_binds_to_document_value(
    member: tuple[UUID, UUID],
) -> None:
    tenant_id, _ = member
    pool = await get_pool()
    name = await naming_module.allocate_name(
        None,
        tenant_id=tenant_id,
        series="SO-{customer}-.#####",
        fields={"customer": "ACME"},
        pool=pool,
    )
    assert name == "SO-ACME-00001"
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        assert await _last_value(admin, tenant_id, "SO-ACME-") == 1
    finally:
        await admin.close()
