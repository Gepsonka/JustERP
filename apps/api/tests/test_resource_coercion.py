"""Typed write-path coercion tests (issue #277).

``PATCH /api/v1/resource/{entity}/{id}`` rewrites every physical column
from the merged document (validated changes over the serialized current
read), so unchanged ``date``/``datetime``/``time``/``decimal``/``uuid``
columns reached asyncpg as ISO strings — ``DataError: 'str' object has
no attribute 'toordinal'`` (500). The write path coerces the merged
values with the write model's own annotations, enforces the database
limits Pydantic does not know (integer ranges, numeric precision,
timestamp range, JSON containers, NUL bytes, lone surrogates), and
rejects garbage with a 400 naming the field; the ``DataError`` safety
net in ``reraise_db_error`` keeps any residual encoding failure a 400.

Regression set (verified to fail without the fix — 500 or uncoerced
write — and pass with it):

- ``test_patch_unrelated_field_keeps_typed_columns``
- ``test_patch_self_link_round_trip``
- ``test_bulk_update_keeps_typed_columns``
- ``test_patch_date_only_value_for_timestamp_matches_create``
- ``test_range_and_encoding_limits_are_400_on_create`` (all cases)
- ``test_range_and_encoding_limits_are_400_on_patch`` (all cases)
- ``test_lone_surrogate_raw_json_is_400``
- ``test_deeply_nested_json_is_400``
- ``test_json_numbers_survive_unrelated_patch``
- ``test_stored_scalar_and_null_json_survive_unrelated_patch``
- ``test_hook_mutation_on_create_is_400``
- ``test_bulk_write_limits_are_400``

Follow-ups (issue #285, verified to fail without the fix and pass with
it, except ``test_json_numbers_survive_unrelated_patch`` which needs
the SQL-written exact numbers to bite a parse-and-reserialise
regression, and ``test_json_nesting_15000_is_400`` which is a 400 at
the request parser either way):

- ``test_json_nesting_depth_cap_create`` (900 ok; 1001/5000 400 ``payload``)
- ``test_json_nesting_depth_cap_patch`` (same cap on PATCH)
- ``test_json_nesting_15000_is_400`` (400, never a 500)
- ``test_check_text_safe_depth_cap`` (900 ok; 1001/5000/15000 400)
- ``test_jsonable_handles_deep_nesting_without_recursion``
- ``test_int_accepts_decimal_integral_strings`` (``"3.0E+9"`` et al.)
- ``test_int_on_numeric_survives_unrelated_patch``
- ``test_column_type_cache_invalidates_on_pure_ddl``

The remaining tests pin the contract (create/PATCH parity, 400 shapes,
unit-level coercion) and pass with or without the fix.

The ``t99.Typed`` scratch entity carries one column per affected type
(kernel suite stays module-free, like ``scratch.py``); the module suites
cover ``masterdata.CurrencyRate``, ``crm.Opportunity``,
``inventory.StockEntry`` and ``sales.Quotation`` through the same path.
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

import asyncpg
import httpx
import pytest
import pytest_asyncio
from erp_api.main import create_app
from erp_api.models import WriteSpec
from erp_api.registries import EngineRegistries
from erp_api.resource.errors import check_text_values, coerce_column_values
from erp_core.controllers import ControllerRegistry
from erp_core.db import close_pool
from erp_core.deps import RequestContext, get_request_context
from erp_core.errors import ValidationError
from erp_core.hooks import HookRegistry
from erp_core.metadata.compiler import CompiledEntity, invalidate_all_cached
from fastapi import FastAPI

ADMIN_DSN = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
)

pytestmark = pytest.mark.db

ENTITY = "t99.Typed"
TABLE = "t99.typed"

_DEFINITION = json.dumps(
    {
        "entity": "Typed",
        "fields": [
            {"name": "title", "type": "data", "required": True},
            {"name": "notes", "type": "text"},
            {
                "name": "status",
                "type": "select",
                "options": {"choices": ["Open", "Closed"]},
                "default": "Open",
            },
            {"name": "qty", "type": "int"},
            {"name": "big", "type": "int"},
            {"name": "amount", "type": "decimal"},
            {"name": "active", "type": "check"},
            {"name": "due_date", "type": "date"},
            {"name": "due_at", "type": "datetime"},
            {"name": "due_time", "type": "time"},
            {"name": "payload", "type": "json"},
            {"name": "friend", "type": "link", "target": ENTITY},
            {"name": "memo", "type": "data", "storage": "custom"},
        ],
    }
)


async def ensure_typed(admin: asyncpg.Connection) -> None:
    """Create the ``t99.Typed`` catalog rows, table and grants."""
    await admin.execute("DROP TABLE IF EXISTS t99.typed")
    await admin.execute("DELETE FROM meta.permission WHERE entity_key = $1", ENTITY)
    await admin.execute("DELETE FROM meta.field WHERE entity_key = $1", ENTITY)
    await admin.execute("DELETE FROM meta.entity WHERE key = $1", ENTITY)
    await admin.execute("CREATE SCHEMA IF NOT EXISTS t99")
    await admin.execute("SELECT core.create_entity_table('t99', 'typed', false)")
    await admin.execute(
        "ALTER TABLE t99.typed"
        " ADD COLUMN title text NOT NULL,"
        " ADD COLUMN notes text,"
        " ADD COLUMN status text NOT NULL DEFAULT 'Open',"
        " ADD COLUMN qty integer,"
        " ADD COLUMN big bigint,"
        " ADD COLUMN amount numeric,"
        " ADD COLUMN active boolean,"
        " ADD COLUMN due_date date,"
        " ADD COLUMN due_at timestamptz,"
        " ADD COLUMN due_time time,"
        " ADD COLUMN payload jsonb,"
        " ADD COLUMN friend uuid"
    )
    await admin.execute(
        "INSERT INTO meta.entity"
        " (key, module, table_name, label, is_submittable, naming_rule,"
        "  title_field, search_fields, definition)"
        " VALUES ($1, 't99', 't99.typed', 'Typed', FALSE,"
        "  $2::jsonb, 'title', ARRAY['name', 'title'], $3::jsonb)",
        ENTITY,
        json.dumps({"series": "TYP-.#####"}),
        _DEFINITION,
    )
    await admin.execute(
        "INSERT INTO meta.field"
        " (entity_key, fieldname, module, fieldtype, label, storage,"
        "  options, required, default_val, in_list_view, in_filter)"
        " VALUES"
        " ($1, 'title', 't99', 'data', 'Title', 'column', NULL, TRUE, NULL, TRUE, TRUE),"
        " ($1, 'notes', 't99', 'text', 'Notes', 'column', NULL, FALSE, NULL, FALSE, FALSE),"
        " ($1, 'status', 't99', 'select', 'Status', 'column',"
        "  $2::jsonb, FALSE, $3::jsonb, TRUE, FALSE),"
        " ($1, 'qty', 't99', 'int', 'Qty', 'column', NULL, FALSE, NULL, FALSE, FALSE),"
        " ($1, 'big', 't99', 'int', 'Big', 'column', NULL, FALSE, NULL, FALSE, FALSE),"
        " ($1, 'amount', 't99', 'decimal', 'Amount', 'column',"
        "  NULL, FALSE, NULL, FALSE, FALSE),"
        " ($1, 'active', 't99', 'check', 'Active', 'column',"
        "  NULL, FALSE, NULL, FALSE, FALSE),"
        " ($1, 'due_date', 't99', 'date', 'Due date', 'column',"
        "  NULL, FALSE, NULL, TRUE, TRUE),"
        " ($1, 'due_at', 't99', 'datetime', 'Due at', 'column',"
        "  NULL, FALSE, NULL, FALSE, FALSE),"
        " ($1, 'due_time', 't99', 'time', 'Due time', 'column',"
        "  NULL, FALSE, NULL, FALSE, FALSE),"
        " ($1, 'payload', 't99', 'json', 'Payload', 'column',"
        "  NULL, FALSE, NULL, FALSE, FALSE),"
        " ($1, 'friend', 't99', 'link', 'Friend', 'column',"
        "  NULL, FALSE, NULL, FALSE, FALSE),"
        " ($1, 'memo', 't99', 'data', 'Memo', 'custom', NULL, FALSE, NULL, FALSE, FALSE)",
        ENTITY,
        json.dumps({"choices": ["Open", "Closed"]}),
        json.dumps("Open"),
    )
    await admin.execute(
        "INSERT INTO meta.permission"
        " (entity_key, role, permlevel, module,"
        "  can_read, can_write, can_create, can_delete, can_submit, can_cancel)"
        " VALUES ($1, 'Tenant Admin', 0, 't99', TRUE, TRUE, TRUE, TRUE, TRUE, TRUE)",
        ENTITY,
    )
    invalidate_all_cached()


async def drop_typed(admin: asyncpg.Connection) -> None:
    """Remove every ``t99.Typed`` catalog row and table."""
    await admin.execute("DELETE FROM meta.permission WHERE entity_key = $1", ENTITY)
    await admin.execute("DELETE FROM meta.field WHERE entity_key = $1", ENTITY)
    await admin.execute("DELETE FROM meta.entity WHERE key = $1", ENTITY)
    await admin.execute("DROP TABLE IF EXISTS t99.typed")
    invalidate_all_cached()


async def _make_member(admin: asyncpg.Connection, tag: str) -> dict[str, UUID]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
        user_id,
        f"coerce277-{tag}-{user_id.hex}@test.example",
    )
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Coerce277 {tag}",
        f"c277-{tag}-{tenant_id.hex[:12]}",
    )
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
    )
    await admin.execute(
        "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, 'Tenant Admin')",
        uuid.uuid4(),
        tenant_id,
    )
    role_id = await admin.fetchval(
        "SELECT id FROM core.role WHERE tenant_id = $1 AND name = 'Tenant Admin'", tenant_id
    )
    await admin.execute(
        "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
        tenant_id,
        user_id,
        role_id,
    )
    return {"tenant_id": tenant_id, "user_id": user_id}


@pytest_asyncio.fixture
async def seed() -> AsyncIterator[dict[str, Any]]:
    admin = await asyncpg.connect(ADMIN_DSN)
    await ensure_typed(admin)
    member = await _make_member(admin, "shop")
    try:
        yield {"member": member}
    finally:
        try:
            await admin.execute("DELETE FROM t99.typed WHERE tenant_id = $1", member["tenant_id"])
            await admin.execute(
                "DELETE FROM core.naming_counter WHERE tenant_id = $1", member["tenant_id"]
            )
            await admin.execute(
                "DELETE FROM events.outbox WHERE tenant_id = $1", member["tenant_id"]
            )
            await admin.execute(
                "DELETE FROM audit.change_log WHERE tenant_id = $1", member["tenant_id"]
            )
            await admin.execute(
                "DELETE FROM core.user_role WHERE tenant_id = $1", member["tenant_id"]
            )
            await admin.execute("DELETE FROM core.role WHERE tenant_id = $1", member["tenant_id"])
            await admin.execute('DELETE FROM core."user" WHERE id = $1', member["user_id"])
            await admin.execute("DELETE FROM core.tenant WHERE id = $1", member["tenant_id"])
            await admin.execute("DELETE FROM auth.users WHERE id = $1", member["user_id"])
        finally:
            await drop_typed(admin)
            await admin.close()


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
    yield
    await close_pool()


def _app_for(member: dict[str, UUID]) -> FastAPI:
    app = create_app()

    def _override() -> RequestContext:
        return RequestContext(
            user_id=str(member["user_id"]),
            tenant_id=str(member["tenant_id"]),
            roles=("Tenant Admin",),
            platform_admin=False,
            principal_type="user",
            scopes=(),
        )

    app.dependency_overrides[get_request_context] = _override
    return app


def _app_with_hook(member: dict[str, UUID], event: str, hook: Any) -> FastAPI:
    """App whose engine registries run one hook on ``t99.Typed``."""
    hooks = HookRegistry()
    hooks.register(ENTITY, event, hook)  # type: ignore[arg-type]
    hooks.freeze(module_order=["t99"])
    controllers = ControllerRegistry()
    controllers.freeze(module_order=["t99"])
    registries = EngineRegistries(
        controllers=controllers, hooks=hooks, order=("t99",), dependencies={"t99": ()}
    )
    app = _app_for(member)
    app.state.engine_registries = registries
    return app


async def _request(app: FastAPI, method: str, path: str, **kwargs: Any) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.request(method, path, **kwargs)


_FULL_BODY = {
    "title": "Typed one",
    "notes": "round-trips",
    "status": "Closed",
    "qty": "3",
    "amount": "12.50",
    "active": True,
    "due_date": "2026-03-01",
    "due_at": "2026-03-01T10:00:00+00:00",
    "due_time": "10:30:00",
    "payload": {"tags": ["a", "b"]},
    "memo": "custom stored",
}


async def _create_full(app: FastAPI, **overrides: Any) -> dict[str, Any]:
    body = {**_FULL_BODY, **overrides}
    response = await _request(app, "POST", f"/api/v1/resource/{ENTITY}", json=body)
    assert response.status_code == 201, response.text
    document: dict[str, Any] = response.json()
    return document


async def test_create_coerces_typed_values(seed: dict[str, Any]) -> None:
    app = _app_for(seed["member"])
    document = await _create_full(app)
    # Decimal arrives as a string; explicit-offset timestamps round-trip.
    assert document["qty"] == 3
    assert document["amount"] == "12.50"
    assert document["due_date"] == "2026-03-01"
    assert document["due_at"] == "2026-03-01T10:00:00+00:00"
    assert document["due_time"] == "10:30:00"
    assert document["active"] is True
    assert json.loads(document["payload"]) == {"tags": ["a", "b"]}
    assert document["memo"] == "custom stored"
    assert document["status"] == "Closed"


async def test_patch_unrelated_field_keeps_typed_columns(seed: dict[str, Any]) -> None:
    """PATCHing one field rewrites every column: typed values must survive."""
    app = _app_for(seed["member"])
    document = await _create_full(app)
    patched = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/{ENTITY}/{document['id']}",
        json={"version": document["version"], "title": "Typed two"},
    )
    assert patched.status_code == 200, patched.text
    updated = patched.json()
    assert updated["title"] == "Typed two"
    assert updated["qty"] == 3
    assert updated["amount"] == "12.50"
    assert updated["due_date"] == "2026-03-01"
    assert updated["due_at"] == "2026-03-01T10:00:00+00:00"
    assert updated["due_time"] == "10:30:00"
    assert updated["active"] is True
    assert json.loads(updated["payload"]) == {"tags": ["a", "b"]}
    assert updated["memo"] == "custom stored"


async def test_patch_each_typed_field(seed: dict[str, Any]) -> None:
    app = _app_for(seed["member"])
    document = await _create_full(app)
    patched = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/{ENTITY}/{document['id']}",
        json={
            "version": document["version"],
            "qty": 7,
            "amount": "0.90",
            "active": False,
            "due_date": "2026-04-02",
            "due_at": "2026-04-02T08:15:00+00:00",
            "due_time": "08:15:00",
            "payload": [1, 2],
            "status": "Open",
        },
    )
    assert patched.status_code == 200, patched.text
    updated = patched.json()
    assert updated["qty"] == 7
    assert updated["amount"] == "0.90"
    assert updated["active"] is False
    assert updated["due_date"] == "2026-04-02"
    assert updated["due_at"] == "2026-04-02T08:15:00+00:00"
    assert updated["due_time"] == "08:15:00"
    assert json.loads(updated["payload"]) == [1, 2]
    assert updated["status"] == "Open"


async def test_patch_self_link_round_trip(seed: dict[str, Any]) -> None:
    app = _app_for(seed["member"])
    first = await _create_full(app, title="first")
    second = await _create_full(app, title="second")
    linked = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/{ENTITY}/{second['id']}",
        json={"version": second["version"], "friend": first["id"]},
    )
    assert linked.status_code == 200, linked.text
    assert linked.json()["friend"] == first["id"]
    # The stored uuid column survives an unrelated PATCH afterwards.
    relabeled = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/{ENTITY}/{second['id']}",
        json={"version": linked.json()["version"], "title": "second renamed"},
    )
    assert relabeled.status_code == 200, relabeled.text
    assert relabeled.json()["friend"] == first["id"]


async def test_bulk_update_keeps_typed_columns(seed: dict[str, Any]) -> None:
    """Bulk update reuses the single PATCH path (issue #277)."""
    app = _app_for(seed["member"])
    document = await _create_full(app)
    response = await _request(
        app,
        "POST",
        f"/api/v1/resource/{ENTITY}/bulk",
        json={
            "mode": "update",
            "items": [{"id": document["id"], "version": document["version"], "title": "Bulk two"}],
        },
    )
    assert response.status_code == 200, response.text
    updated = response.json()["items"][0]
    assert updated["title"] == "Bulk two"
    assert updated["due_date"] == "2026-03-01"
    assert updated["amount"] == "12.50"


async def test_patch_date_only_value_for_timestamp_matches_create(
    seed: dict[str, Any],
) -> None:
    """A date-only value lands on the same instant through PATCH as create."""
    app = _app_for(seed["member"])
    created = await _create_full(app, due_at="2026-05-06")
    other = await _create_full(app, title="other")
    patched = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/{ENTITY}/{other['id']}",
        json={"version": other["version"], "due_at": "2026-05-06"},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["due_at"] == created["due_at"]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("due_date", "not-a-date"),
        ("due_date", ""),
        ("due_at", "not-a-timestamp"),
        ("due_at", ""),
        ("due_time", "not-a-time"),
        ("due_time", ""),
        ("qty", "abc"),
        ("qty", ""),
        ("qty", "3.5"),
        ("amount", "abc"),
        ("amount", ""),
        ("active", "maybe"),
        ("friend", "not-a-uuid"),
        ("status", "Bogus"),
    ],
)
async def test_patch_malformed_values_are_400(seed: dict[str, Any], field: str, value: str) -> None:
    app = _app_for(seed["member"])
    document = await _create_full(app)
    response = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/{ENTITY}/{document['id']}",
        json={"version": document["version"], field: value},
    )
    assert response.status_code == 400, response.text
    assert any(error["field"] == field for error in response.json()["errors"]), response.text


@pytest.mark.parametrize("field", ["due_date", "due_at", "due_time", "qty", "amount", "friend"])
async def test_patch_null_for_plain_column_is_400(seed: dict[str, Any], field: str) -> None:
    app = _app_for(seed["member"])
    document = await _create_full(app)
    response = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/{ENTITY}/{document['id']}",
        json={"version": document["version"], field: None},
    )
    assert response.status_code == 400, response.text
    assert any(error["field"] == field for error in response.json()["errors"]), response.text


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("due_date", "not-a-date"),
        ("due_date", ""),
        ("due_at", "not-a-timestamp"),
        ("qty", "abc"),
        ("amount", "abc"),
        ("friend", "not-a-uuid"),
    ],
)
async def test_create_malformed_values_are_400(
    seed: dict[str, Any], field: str, value: str
) -> None:
    app = _app_for(seed["member"])
    body = {**_FULL_BODY, field: value}
    response = await _request(app, "POST", f"/api/v1/resource/{ENTITY}", json=body)
    assert response.status_code == 400, response.text
    assert any(error["field"] == field for error in response.json()["errors"]), response.text


#: Range and encoding limits Pydantic does not know (issue #277, item 1).
#: Every case is a 400 naming the field on create AND on PATCH — never a
#: 500 from the codecs or the server.
_ABUSE_CASES = [
    ("qty", 3000000000),  # int32 column overflow
    ("qty", -3000000000),
    ("big", 2**70),  # bigint column overflow (JSON number)
    ("big", "9" * 400),  # bigint column overflow (decimal string)
    ("amount", "1e999999999"),  # numeric exponent too large
    ("amount", "Infinity"),  # numeric rejects infinity
    ("due_at", "0001-01-01T00:00:00+14:00"),  # instant before year 1
    ("due_at", "9999-12-31T23:59:59-12:00"),  # instant after year 9999
    ("payload", 3),  # JSON scalars are rejected: objects/arrays only
    ("payload", True),
    ("payload", "text"),
    ("payload", "[" + "9" * 5000 + "]"),  # 5000-digit integer: int parsing fails
    ("payload", {"nested": "a\x00b"}),  # NUL byte in nested JSON text
    ("title", "a\x00b"),  # NUL byte in text
    ("memo", "a\x00b"),  # NUL byte in a custom-storage field
]


@pytest.mark.parametrize(("field", "value"), _ABUSE_CASES)
async def test_range_and_encoding_limits_are_400_on_create(
    seed: dict[str, Any], field: str, value: Any
) -> None:
    app = _app_for(seed["member"])
    body = {**_FULL_BODY, field: value}
    response = await _request(app, "POST", f"/api/v1/resource/{ENTITY}", json=body)
    assert response.status_code == 400, response.text
    assert any(error["field"] == field for error in response.json()["errors"]), response.text


@pytest.mark.parametrize(("field", "value"), _ABUSE_CASES)
async def test_range_and_encoding_limits_are_400_on_patch(
    seed: dict[str, Any], field: str, value: Any
) -> None:
    app = _app_for(seed["member"])
    document = await _create_full(app)
    response = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/{ENTITY}/{document['id']}",
        json={"version": document["version"], field: value},
    )
    assert response.status_code == 400, response.text
    assert any(error["field"] == field for error in response.json()["errors"]), response.text


async def test_bulk_write_limits_are_400(seed: dict[str, Any]) -> None:
    """Bulk create/update surface the same field-named 400s (issue #277)."""
    app = _app_for(seed["member"])
    created = await _request(
        app,
        "POST",
        f"/api/v1/resource/{ENTITY}/bulk",
        json={"mode": "create", "items": [{**_FULL_BODY, "qty": 3000000000}]},
    )
    assert created.status_code == 400, created.text

    document = await _create_full(app)
    updated = await _request(
        app,
        "POST",
        f"/api/v1/resource/{ENTITY}/bulk",
        json={
            "mode": "update",
            "items": [{"id": document["id"], "version": document["version"], "qty": 2**70}],
        },
    )
    assert updated.status_code == 400, updated.text


async def test_lone_surrogate_raw_json_is_400(seed: dict[str, Any]) -> None:
    """Lone surrogates travel as raw JSON escapes (httpx cannot encode them)."""
    app = _app_for(seed["member"])
    headers = {"content-type": "application/json"}
    raw = json.dumps({**_FULL_BODY, "title": "\ud800"}, ensure_ascii=True).encode("ascii")
    created = await _request(
        app, "POST", f"/api/v1/resource/{ENTITY}", content=raw, headers=headers
    )
    assert created.status_code == 400, created.text
    assert any(error["field"] == "title" for error in created.json()["errors"]), created.text

    document = await _create_full(app)
    raw_patch = json.dumps(
        {"version": document["version"], "title": "\ud800"}, ensure_ascii=True
    ).encode("ascii")
    patched = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/{ENTITY}/{document['id']}",
        content=raw_patch,
        headers=headers,
    )
    assert patched.status_code == 400, patched.text
    assert any(error["field"] == "title" for error in patched.json()["errors"]), patched.text


async def test_deeply_nested_json_is_400(seed: dict[str, Any]) -> None:
    """100k-deep JSON nesting is a 400, not a ``RecursionError`` 500."""
    app = _app_for(seed["member"])
    headers = {"content-type": "application/json"}
    nested = b"[" * 100000 + b"]" * 100000
    created = await _request(
        app,
        "POST",
        f"/api/v1/resource/{ENTITY}",
        content=b'{"title": "Deep", "payload": ' + nested + b"}",
        headers=headers,
    )
    assert created.status_code == 400, created.text

    document = await _create_full(app)
    patched = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/{ENTITY}/{document['id']}",
        content=b'{"version": '
        + str(document["version"]).encode()
        + b', "payload": '
        + nested
        + b"}",
        headers=headers,
    )
    assert patched.status_code == 400, patched.text


def _nested_payload(depth: int) -> bytes:
    """One nested-array JSON value ``depth`` levels deep."""
    return b"[" * depth + b"]" * depth


@pytest.mark.parametrize(("depth", "ok"), [(900, True), (1001, False), (5000, False)])
async def test_json_nesting_depth_cap_create(seed: dict[str, Any], depth: int, ok: bool) -> None:
    """Nesting around the 1000-level cap: 900 succeeds, deeper is a 400.

    Without the cap (issue #285) 1001 and 5000 levels reach the recursive
    ``_jsonable`` after the INSERT and roll back as a 500; with it they
    are a 400 naming ``payload`` before the write.
    """
    app = _app_for(seed["member"])
    headers = {"content-type": "application/json"}
    created = await _request(
        app,
        "POST",
        f"/api/v1/resource/{ENTITY}",
        content=b'{"title": "Deep", "payload": ' + _nested_payload(depth) + b"}",
        headers=headers,
    )
    if ok:
        assert created.status_code == 201, created.text
    else:
        assert created.status_code == 400, created.text
        assert any(error["field"] == "payload" for error in created.json()["errors"]), created.text


async def test_json_nesting_15000_is_400(seed: dict[str, Any]) -> None:
    """15000-deep nesting is a 400, never a 500 (issue #285).

    The request JSON parser itself rejects this depth (400 naming the
    body); shallower hostile depths reach the field-named depth cap
    above. Either way the client sees a 400, not a ``RecursionError``
    500 that rolls the transaction back.
    """
    app = _app_for(seed["member"])
    headers = {"content-type": "application/json"}
    created = await _request(
        app,
        "POST",
        f"/api/v1/resource/{ENTITY}",
        content=b'{"title": "Deep", "payload": ' + _nested_payload(15000) + b"}",
        headers=headers,
    )
    assert created.status_code == 400, created.text


@pytest.mark.parametrize(("depth", "ok"), [(900, True), (1001, False), (5000, False)])
async def test_json_nesting_depth_cap_patch(seed: dict[str, Any], depth: int, ok: bool) -> None:
    """PATCH honours the same depth cap as create (issue #285)."""
    app = _app_for(seed["member"])
    document = await _create_full(app)
    headers = {"content-type": "application/json"}
    patched = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/{ENTITY}/{document['id']}",
        content=b'{"version": '
        + str(document["version"]).encode()
        + b', "payload": '
        + _nested_payload(depth)
        + b"}",
        headers=headers,
    )
    if ok:
        assert patched.status_code == 200, patched.text
    else:
        assert patched.status_code == 400, patched.text
        assert any(error["field"] == "payload" for error in patched.json()["errors"]), patched.text


@pytest.mark.parametrize(
    ("depth", "ok"),
    [(900, True), (1001, False), (5000, False), (15000, False)],
)
def test_check_text_safe_depth_cap(depth: int, ok: bool) -> None:
    """Unit-level depth cap: iterative scan rejects without recursion."""
    from erp_api.resource.errors import _check_text_safe

    nested: Any = []
    current = nested
    for _ in range(depth - 1):
        child: list[Any] = []
        current.append(child)
        current = child
    if ok:
        _check_text_safe(ENTITY, "payload", nested)
    else:
        with pytest.raises(ValidationError) as exc_info:
            _check_text_safe(ENTITY, "payload", nested)
        assert exc_info.value.field_errors[0]["field"] == "payload"


def test_jsonable_handles_deep_nesting_without_recursion() -> None:
    """The iterative ``_jsonable`` never raises ``RecursionError``."""
    from erp_api.resource.common import _jsonable

    for depth in (900, 1001, 5000, 15000):
        nested: Any = []
        current = nested
        for _ in range(depth - 1):
            child: list[Any] = []
            current.append(child)
            current = child
        _jsonable(nested)


async def test_json_numbers_survive_unrelated_patch(seed: dict[str, Any]) -> None:
    """Stored JSON text binds back unchanged: no ``float`` rewriting.

    The exact numbers are written through SQL (issue #285): storing them
    through the API would already normalise ``12.50`` to ``12.5`` via the
    request's ``float`` parse, so the test would pass even with a
    parse-and-reserialise bug. ``jsonb`` preserves the scale, so a
    rewrite would change the text and fail the equality below.
    """
    app = _app_for(seed["member"])
    document = await _create_full(app, title="Json one")
    exact = '{"n": 12.50, "i": 1180591620717411303424, "big": 123456789012345678901234567890.5}'
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await admin.execute(
            "UPDATE t99.typed SET payload = $1::jsonb WHERE id = $2",
            exact,
            UUID(document["id"]),
        )
    finally:
        await admin.close()
    reread = await _request(app, "GET", f"/api/v1/resource/{ENTITY}/{document['id']}")
    assert reread.status_code == 200, reread.text
    before = reread.json()["payload"]
    assert "12.50" in before, before
    patched = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/{ENTITY}/{document['id']}",
        json={"version": reread.json()["version"], "title": "Json two"},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["payload"] == before


async def test_stored_scalar_and_null_json_survive_unrelated_patch(
    seed: dict[str, Any],
) -> None:
    """Legacy scalar/``null`` JSON survives an unrelated PATCH (issue #277)."""
    app = _app_for(seed["member"])
    document = await _create_full(app)
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await admin.execute(
            "UPDATE t99.typed SET payload = '3'::jsonb WHERE id = $1", UUID(document["id"])
        )
    finally:
        await admin.close()
    reread = await _request(app, "GET", f"/api/v1/resource/{ENTITY}/{document['id']}")
    assert reread.status_code == 200, reread.text
    assert reread.json()["payload"] == "3"
    patched = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/{ENTITY}/{document['id']}",
        json={"version": reread.json()["version"], "title": "Scalar kept"},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["payload"] == "3"

    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await admin.execute(
            "UPDATE t99.typed SET payload = 'null'::jsonb WHERE id = $1", UUID(document["id"])
        )
    finally:
        await admin.close()
    nulled = await _request(app, "GET", f"/api/v1/resource/{ENTITY}/{document['id']}")
    assert nulled.status_code == 200, nulled.text
    renamed = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/{ENTITY}/{document['id']}",
        json={"version": nulled.json()["version"], "title": "Null kept"},
    )
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["payload"] == nulled.json()["payload"]


async def test_hook_mutation_on_create_is_400(seed: dict[str, Any]) -> None:
    """Hook-injected garbage on create is a 400 naming the field (issue #277)."""

    async def _spoil(doc: Any, ctx: Any) -> None:
        del ctx
        doc["due_date"] = "not-a-date"

    app = _app_with_hook(seed["member"], "before_insert", _spoil)
    response = await _request(app, "POST", f"/api/v1/resource/{ENTITY}", json=_FULL_BODY)
    assert response.status_code == 400, response.text
    assert any(error["field"] == "due_date" for error in response.json()["errors"]), response.text


def _typed_spec() -> WriteSpec:
    """In-memory write spec for the ``t99.Typed`` shape (no database)."""
    from erp_core.metadata.compiler import CompiledField

    fields = [
        CompiledField(
            name=name,
            type=fieldtype,
            label=name,
            storage=storage,
            module="t99",
            required=name == "title",
        )
        for name, fieldtype, storage in [
            ("title", "data", "column"),
            ("notes", "text", "column"),
            ("status", "select", "column"),
            ("qty", "int", "column"),
            ("big", "int", "column"),
            ("amount", "decimal", "column"),
            ("active", "check", "column"),
            ("due_date", "date", "column"),
            ("due_at", "datetime", "column"),
            ("due_time", "time", "column"),
            ("payload", "json", "column"),
            ("friend", "link", "column"),
            ("memo", "data", "custom"),
        ]
    ]
    entity = CompiledEntity(
        key=ENTITY,
        module="t99",
        table=TABLE,
        label="Typed",
        metadata_version=1,
        fields=fields,
    )
    return WriteSpec(entity)


def test_coerce_column_values_parses_read_serializations() -> None:
    """Read-serialized strings coerce back to bindable values (issue #277)."""
    spec = _typed_spec()
    column_types = {"qty": "integer", "big": "bigint"}
    coerced = coerce_column_values(
        ENTITY,
        spec,
        {
            "title": "x",
            "qty": 3,
            "big": 2**40,
            "amount": "12.50",
            "active": True,
            "due_date": "2026-03-01",
            "due_at": "2026-03-01T10:00:00+00:00",
            "due_time": "10:30:00",
            "friend": "01a1981b-b060-7850-ac6f-0d651f9011c4",
            "memo": "custom",
            "notes": None,
        },
        column_types=column_types,
    )
    assert coerced["qty"] == 3
    assert coerced["big"] == 2**40
    assert coerced["amount"] == Decimal("12.50")
    assert coerced["due_date"] == date(2026, 3, 1)
    assert coerced["due_at"] == datetime(2026, 3, 1, 10, 0, tzinfo=UTC)
    assert coerced["due_time"].isoformat() == "10:30:00"
    assert coerced["friend"] == UUID("01a1981b-b060-7850-ac6f-0d651f9011c4")
    assert coerced["notes"] is None
    assert coerced["memo"] == "custom"


def test_coerce_naive_datetimes_normalise_to_utc() -> None:
    """Naive timestamps bind as UTC on every host (issue #277, item 5)."""
    spec = _typed_spec()
    coerced = coerce_column_values(ENTITY, spec, {"due_at": "2026-03-01"}, column_types={})
    assert coerced["due_at"] == datetime(2026, 3, 1, 0, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("due_date", "not-a-date"),
        ("due_date", ""),
        ("due_at", "not-a-timestamp"),
        ("due_time", "not-a-time"),
        ("qty", "abc"),
        ("qty", "3.5"),
        ("qty", 3000000000),
        ("big", 2**70),
        ("amount", "abc"),
        ("amount", "1e999999999"),
        ("amount", "Infinity"),
        ("due_at", "0001-01-01T00:00:00+14:00"),
        ("due_at", "9999-12-31T23:59:59-12:00"),
        ("payload", 3),
        ("payload", "text"),
        ("title", "a\x00b"),
        ("title", "\ud800"),
        ("active", "maybe"),
        ("friend", "not-a-uuid"),
    ],
)
def test_coerce_column_values_rejects_garbage(field: str, value: Any) -> None:
    """Unparseable values are a 400 naming the field, never a 500."""
    with pytest.raises(ValidationError) as exc_info:
        coerce_column_values(
            ENTITY, _typed_spec(), {field: value}, column_types={"qty": "integer", "big": "bigint"}
        )
    assert exc_info.value.field_errors[0]["field"] == field


def test_int_range_fallbacks() -> None:
    """Unknown physical types skip the range; ``numeric`` uses numeric limits."""
    spec = _typed_spec()
    assert (
        coerce_column_values(ENTITY, spec, {"qty": 3000000000}, column_types={})["qty"]
        == 3000000000
    )
    assert (
        coerce_column_values(ENTITY, spec, {"qty": 2**70}, column_types={"qty": "numeric"})["qty"]
        == 2**70
    )


@pytest.mark.parametrize("value", ["3.0E+9", "3E+9", "3000000000", " 3.0E+9 "])
def test_int_accepts_decimal_integral_strings(value: str) -> None:
    """``int`` on ``numeric`` accepts asyncpg's exponent strings (#285).

    ``numeric`` trailing-zero values decode as ``Decimal('3.0E+9')`` and
    read back as the string ``"3.0E+9``; ``TypeAdapter(int)`` rejects
    that, so any unrelated PATCH 400d. Decimal-parsable integral
    strings coerce to the same integer.
    """
    spec = _typed_spec()
    assert (
        coerce_column_values(ENTITY, spec, {"qty": value}, column_types={"qty": "numeric"})["qty"]
        == 3000000000
    )


@pytest.mark.parametrize("value", ["3.5", "3.5E+0", "Infinity", "NaN", "abc", ""])
def test_int_rejects_non_integral_strings(value: str) -> None:
    """Fractional, non-finite and garbage strings stay a 400."""
    with pytest.raises(ValidationError) as exc_info:
        coerce_column_values(ENTITY, _typed_spec(), {"qty": value}, column_types={"qty": "numeric"})
    assert exc_info.value.field_errors[0]["field"] == "qty"


async def test_int_on_numeric_survives_unrelated_patch(seed: dict[str, Any]) -> None:
    """An ``int`` field on a ``numeric`` column never breaks PATCHes."""
    app = _app_for(seed["member"])
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        # Pure-DDL widening (no catalog sync, so the metadata etag is
        # unchanged): with the stale etag-keyed cache this kept rejecting
        # valid values until restart (issue #285, item 3).
        await admin.execute("ALTER TABLE t99.typed ALTER COLUMN qty TYPE numeric")
        document = await _create_full(app, title="Numeric int", qty=3000000000)
    finally:
        await admin.close()
    reread = await _request(app, "GET", f"/api/v1/resource/{ENTITY}/{document['id']}")
    assert reread.status_code == 200, reread.text
    assert reread.json()["qty"] == "3.0E+9", reread.text
    patched = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/{ENTITY}/{document['id']}",
        json={"version": reread.json()["version"], "title": "Numeric intact"},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["qty"] == "3.0E+9", patched.text


async def test_column_type_cache_invalidates_on_pure_ddl(seed: dict[str, Any]) -> None:
    """A pure-DDL ``ALTER COLUMN TYPE`` is visible without a restart."""
    from erp_api.resource.errors import _column_types

    app = _app_for(seed["member"])
    primed = await _create_full(app, title="Cache prime", qty=100)
    assert primed["qty"] == 100
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await admin.execute("ALTER TABLE t99.typed ALTER COLUMN qty TYPE bigint")
    finally:
        await admin.close()
    # ``qty`` at 3B overflows ``integer`` but fits ``bigint``: the stale
    # cache fails closed (400), the fingerprint refetch lets it through.
    patched = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/{ENTITY}/{primed['id']}",
        json={"version": primed["version"], "qty": 3000000000},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["qty"] == 3000000000
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        fingerprint_types = await _column_types(admin, "t99", "typed", etag="stale")
    finally:
        await admin.close()
    assert fingerprint_types.get("qty") == "bigint"


def test_check_text_values_rejects_nul_and_surrogates() -> None:
    """Custom-JSON text is scanned too (issue #277, item 1)."""
    check_text_values(ENTITY, {"memo": "fine", "payload": {"nested": ["fine"]}})
    with pytest.raises(ValidationError) as exc_info:
        check_text_values(ENTITY, {"memo": "a\x00b"})
    assert exc_info.value.field_errors[0]["field"] == "memo"
    with pytest.raises(ValidationError) as exc_info:
        check_text_values(ENTITY, {"payload": ["\ud800"]})
    assert exc_info.value.field_errors[0]["field"] == "payload"
