"""Which copies of records an anonymization and a cleared field empty (issue #568)."""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from erp_core.data import Table
from erp_core.kernel import record_copies
from erp_core.kernel.erasures import ANY_RECORD, erasures_so_far, record_name
from erp_core.kernel.record_copies import (
    copies,
    forget_copies,
    forget_field_copies,
    keeps_copies,
)
from erp_core.kernel.stored_answers import value_of
from erp_core.outbox import emit_event

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")
LEAD = "crm.Lead"


@pytest_asyncio.fixture
async def db() -> AsyncIterator[asyncpg.Connection]:
    """A connection whose work is rolled back."""
    connection = await asyncpg.connect(ADMIN_DSN)
    transaction = connection.transaction()
    await transaction.start()
    yield connection
    await transaction.rollback()
    await connection.close()


async def make_tenant(db: asyncpg.Connection) -> UUID:
    tenant_id = uuid.uuid4()
    await db.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, 'Copies', $2)",
        tenant_id,
        f"copies-{tenant_id.hex}",
    )
    return tenant_id


async def emit(db: asyncpg.Connection, tenant_id: UUID, **more: Any) -> UUID:
    values = {"payload": {"values": {"email": "a@b.example"}}, "entity_key": LEAD, **more}
    return await emit_event(db, tenant_id=tenant_id, event_type=f"{LEAD}.updated", **values)


async def emptied(db: asyncpg.Connection, *events: UUID) -> list[bool]:
    rows = await db.fetch("SELECT id, payload, emptied_at FROM events.outbox")
    by_id = {row["id"]: row for row in rows}
    found = []
    for event in events:
        row = by_id[event]
        assert (row["payload"] == "{}") == (row["emptied_at"] is not None)
        found.append(row["emptied_at"] is not None)
    return found


def test_a_table_must_be_able_to_keep_copies() -> None:
    columns = ("id", "text", "records", "emptied_at")
    lacking = Table("x.notes", columns=("id", "text"), register=False)
    with pytest.raises(ValueError, match="records"):
        keeps_copies(lacking, instead={"text": ""})
    with pytest.raises(ValueError, match="other"):
        keeps_copies(Table("x.notes", columns=columns, register=False), instead={"other": ""})
    known = copies()[0]
    keeps_copies(known.table, instead=known.instead)
    with pytest.raises(ValueError, match="says already"):
        keeps_copies(known.table, instead={"payload": "[]"})


@pytest.mark.db
async def test_only_the_copies_of_the_records_go(db: asyncpg.Connection) -> None:
    ours, theirs = await make_tenant(db), await make_tenant(db)
    person, other = uuid.uuid4(), uuid.uuid4()
    events = [
        await emit(db, ours, document_id=person),
        await emit(db, ours, document_id=other),
        # The text may quote anybody.
        await emit(db, ours, document_id=other, records=[ANY_RECORD]),
        await emit(db, ours),
        await emit(db, ours, document_id=other, records=[record_name(LEAD, person)]),
        await emit(db, ours, document_id=person, records=()),
        await emit(db, theirs, document_id=person),
    ]
    count = await erasures_so_far(db, tenant_id=ours)
    assert await forget_copies(db, tenant_id=ours, records={LEAD: [person]}) == 4
    assert await emptied(db, *events) == [True, False, True, True, True, False, False]
    assert await erasures_so_far(db, tenant_id=ours) == count + 1
    assert await erasures_so_far(db, tenant_id=theirs) == 0
    # What is empty already is left alone.
    assert await forget_copies(db, tenant_id=ours, records={LEAD: [person]}) == 0


@pytest.mark.db
async def test_a_module_that_is_not_installed_is_no_problem(
    db: asyncpg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(record_copies, "_copies", dict(record_copies._copies))
    table = Table("nowhere.notes", columns=("id", "text", "records", "emptied_at"), register=False)
    keeps_copies(table, instead={"text": ""})
    tenant_id, person = await make_tenant(db), uuid.uuid4()
    event = await emit(db, tenant_id, document_id=person)
    await forget_copies(db, tenant_id=tenant_id, records={LEAD: [person]})
    assert await emptied(db, event) == [True]


@pytest.mark.db
async def test_a_cleared_field_takes_the_copies_that_have_a_value_in_it(
    db: asyncpg.Connection,
) -> None:
    tenant_id = await make_tenant(db)
    with_field = {"values": {"custom": {"shoe_size": 43}}}
    events = [
        await emit(db, tenant_id, document_id=uuid.uuid4(), payload=with_field),
        await emit(db, tenant_id, document_id=uuid.uuid4(), payload={"shoe_size": None}),
        await emit(db, tenant_id, document_id=uuid.uuid4(), payload={"note": "shoe_size"}),
        await emit(
            db, tenant_id, document_id=uuid.uuid4(), entity_key="crm.Contact", payload=with_field
        ),
    ]
    cleared = await forget_field_copies(db, tenant_id=tenant_id, entities=[LEAD], field="shoe_size")
    assert cleared == 1
    assert await emptied(db, *events) == [True, False, False, False]


@pytest.mark.db
@pytest.mark.parametrize(
    ("text", "has_value"),
    [
        ('{"shoe_size":43}', True),
        ('{"shoe_size": "nullable"}', True),
        ("cannot use {'shoe_size': 43}", True),
        (r'{"message": "{\"shoe_size\": 43}"}', True),
        ('{"shoe_size": null, "email": "a@b.example"}', False),
        ("{'shoe_size': None}", False),
        ('{"old_shoe_size": 43, "shoe_size_eu": 43}', False),
    ],
)
async def test_what_counts_as_a_value(db: asyncpg.Connection, text: str, has_value: bool) -> None:
    assert await db.fetchval("SELECT $1::text ~ $2", text, value_of("shoe_size")) == has_value


@pytest.mark.db
@pytest.mark.parametrize("analyzed", [False, True])
async def test_a_run_of_many_records_finds_its_copies_quickly(
    db: asyncpg.Connection, analyzed: bool
) -> None:
    """Whatever Postgres knows of the tables: a bad plan takes minutes, a good one a second."""
    tenant_id, records = await make_tenant(db), [uuid.uuid4() for _ in range(20_000)]
    names = [record_name(LEAD, record) for record in records]
    rows = " FROM unnest($2::text[]) WITH ORDINALITY AS record(name, place)"
    await db.execute(
        "INSERT INTO events.outbox (tenant_id, event_type, entity_key, payload, records)"
        f" SELECT $1, 'crm.Lead.updated', 'crm.Lead', '{{\"a\": 1}}', ARRAY[name]{rows}",
        tenant_id,
        names,
    )
    await db.execute(
        "INSERT INTO core.idempotency_key"
        " (tenant_id, user_id, key, fingerprint, status_code, response_body, records)"
        f" SELECT $1, gen_random_uuid(), place::text, 'f', 200, '{{\"a\": 1}}', ARRAY[name]{rows}",
        tenant_id,
        names,
    )
    if analyzed:
        await db.execute("ANALYZE events.outbox, core.idempotency_key")
    await db.execute("SET LOCAL statement_timeout = '10s'")
    assert await forget_copies(db, tenant_id=tenant_id, records={LEAD: records}) == 40_000
