"""Aggregate endpoint tests (issue #178, ARCHITECTURE.md §12).

``GET /api/v1/resource/{entity}/aggregate`` over scratch ``t178``
entities (the ``t28`` pattern from the timeline suite): a submittable
``t178.Ticket`` parent with a ``select`` status, a ``check`` flag, a
``link`` to ``t178.Customer``, ``date``/``datetime`` columns, numeric
columns, and a permlevel-1 ``select`` custom field.

Runs against the shared local database with per-test tenants; everything
seeded is deleted afterwards and the shared ``meta`` catalog rows are
reset.
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import asyncpg
import httpx
import pytest
import pytest_asyncio
from erp_api.main import create_app
from erp_api.openapi_tenant import _entity_paths
from erp_core.db import close_pool
from erp_core.deps import RequestContext, get_request_context
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.testing import create_identity_user, delete_identity_user
from erp_core.testing.schema import create_entity_table
from fastapi import FastAPI

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")

pytestmark = pytest.mark.db

PARENT = "t178.Ticket"
TARGET = "t178.Customer"

_STATUSES = ["Open", "Pending", "Closed"]


async def _make_member(admin: asyncpg.Connection, tag: str, roles: list[str]) -> dict[str, UUID]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    email = f"res178api-{tag}-{user_id.hex}@test.example"
    slug = f"r178api-{tag}-{tenant_id.hex[:12]}"
    await create_identity_user(admin, user_id, email)
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Res178 API {tag}",
        slug,
    )
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
    )
    for role in roles:
        await admin.execute(
            "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, $3)",
            uuid.uuid4(),
            tenant_id,
            role,
        )
        role_id = await admin.fetchval(
            "SELECT id FROM core.role WHERE tenant_id = $1 AND name = $2", tenant_id, role
        )
        await admin.execute(
            "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
            tenant_id,
            user_id,
            role_id,
        )
    return {"tenant_id": tenant_id, "user_id": user_id}


@pytest_asyncio.fixture
async def aggregate_seed() -> AsyncIterator[dict[str, Any]]:
    """Scratch entities, two tenants, a hidden custom select field."""
    admin = await asyncpg.connect(ADMIN_DSN)
    member = await _make_member(admin, "shop", ["Tenant Admin"])
    seller_id = uuid.uuid4()
    await create_identity_user(admin, seller_id, f"res178api-seller-{seller_id.hex}@test.example")
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)',
        seller_id,
        member["tenant_id"],
    )
    await admin.execute(
        "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, 'Sales User')",
        uuid.uuid4(),
        member["tenant_id"],
    )
    seller_role_id = await admin.fetchval(
        "SELECT id FROM core.role WHERE tenant_id = $1 AND name = 'Sales User'",
        member["tenant_id"],
    )
    await admin.execute(
        "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
        member["tenant_id"],
        seller_id,
        seller_role_id,
    )
    outsider = await _make_member(admin, "stranger", ["Tenant Admin"])
    await admin.execute("DROP TABLE IF EXISTS t178.ticket")
    await admin.execute("DROP TABLE IF EXISTS t178.customer")
    await admin.execute("DELETE FROM meta.permission WHERE entity_key IN ($1, $2)", PARENT, TARGET)
    await admin.execute("DELETE FROM meta.field WHERE entity_key IN ($1, $2)", PARENT, TARGET)
    await admin.execute("DELETE FROM meta.entity WHERE key IN ($1, $2)", PARENT, TARGET)
    await admin.execute("CREATE SCHEMA IF NOT EXISTS t178")
    await create_entity_table(admin, "t178", "ticket")
    await admin.execute(
        "ALTER TABLE t178.ticket ADD COLUMN status text,"
        " ADD COLUMN urgent boolean,"
        " ADD COLUMN customer uuid,"
        " ADD COLUMN opened_on date,"
        " ADD COLUMN closed_at timestamptz,"
        " ADD COLUMN hours integer,"
        " ADD COLUMN amount numeric"
    )
    await create_entity_table(admin, "t178", "customer")
    await admin.execute(
        "INSERT INTO meta.entity"
        " (key, module, table_name, label, is_submittable, naming_rule, definition)"
        " VALUES ($1, 't178', 't178.ticket', 'Ticket', TRUE,"
        " $2::jsonb, $3::jsonb)",
        PARENT,
        json.dumps({"series": "T178-TIX-.#####"}),
        json.dumps(
            {
                "entity": "Ticket",
                "fields": [
                    {
                        "name": "status",
                        "type": "select",
                        "options": {"choices": _STATUSES},
                    },
                    {"name": "urgent", "type": "check"},
                    {"name": "customer", "type": "link", "target": TARGET},
                    {"name": "opened_on", "type": "date"},
                    {"name": "closed_at", "type": "datetime"},
                    {"name": "hours", "type": "int"},
                    {"name": "amount", "type": "decimal"},
                    {"name": "channel", "type": "select", "storage": "custom"},
                ],
            }
        ),
    )
    await admin.execute(
        "INSERT INTO meta.entity"
        " (key, module, table_name, label, is_submittable, naming_rule, definition)"
        " VALUES ($1, 't178', 't178.customer', 'Customer', FALSE,"
        " $2::jsonb, $3::jsonb)",
        TARGET,
        json.dumps({"series": "T178-CUS-.#####"}),
        json.dumps({"entity": "Customer", "fields": []}),
    )
    await admin.execute(
        "INSERT INTO meta.field (entity_key, fieldname, module, fieldtype, label, storage)"
        " VALUES ($1, 'status', 't178', 'select', 'Status', 'column'),"
        " ($1, 'urgent', 't178', 'check', 'Urgent', 'column'),"
        " ($1, 'customer', 't178', 'link', 'Customer', 'column'),"
        " ($1, 'opened_on', 't178', 'date', 'Opened on', 'column'),"
        " ($1, 'closed_at', 't178', 'datetime', 'Closed at', 'column'),"
        " ($1, 'hours', 't178', 'int', 'Hours', 'column'),"
        " ($1, 'amount', 't178', 'decimal', 'Amount', 'column'),"
        " ($1, 'channel', 't178', 'select', 'Channel', 'custom')",
        PARENT,
    )
    # The channel select lives above permlevel 0: Tenant Admin sees it,
    # Sales User gets a 400 grouping by it.
    await admin.execute(
        "UPDATE meta.field SET permlevel = 1 WHERE entity_key = $1 AND fieldname = 'channel'",
        PARENT,
    )
    for entity_key in (PARENT, TARGET):
        await admin.execute(
            "INSERT INTO meta.permission"
            " (entity_key, role, permlevel, module,"
            "  can_read, can_write, can_create, can_delete, can_submit, can_cancel)"
            " VALUES ($1, 'Tenant Admin', 0, 't178', TRUE, TRUE, TRUE, TRUE, TRUE, TRUE)",
            entity_key,
        )
    await admin.execute(
        "INSERT INTO meta.permission"
        " (entity_key, role, permlevel, module,"
        "  can_read, can_write, can_create, can_delete, can_submit, can_cancel)"
        " VALUES ($1, 'Tenant Admin', 1, 't178', TRUE, TRUE, TRUE, TRUE, TRUE, TRUE)",
        PARENT,
    )
    for entity_key in (PARENT, TARGET):
        await admin.execute(
            "INSERT INTO meta.permission"
            " (entity_key, role, permlevel, module,"
            "  can_read, can_write, can_create, can_delete, can_submit, can_cancel)"
            " VALUES ($1, 'Sales User', 0, 't178', TRUE, FALSE, FALSE, FALSE, FALSE, FALSE)",
            entity_key,
        )
    invalidate_all_cached()
    try:
        yield {
            "member": member,
            "seller_id": seller_id,
            "outsider": outsider,
            "admin": admin,
        }
    finally:
        try:
            await admin.execute("SET session_replication_role = 'replica'")
            try:
                for tenant_id in (member["tenant_id"], outsider["tenant_id"]):
                    await admin.execute("DELETE FROM t178.ticket WHERE tenant_id = $1", tenant_id)
                    await admin.execute("DELETE FROM t178.customer WHERE tenant_id = $1", tenant_id)
                    await admin.execute(
                        "DELETE FROM core.naming_counter WHERE tenant_id = $1", tenant_id
                    )
                    await admin.execute(
                        "DELETE FROM audit.change_log WHERE tenant_id = $1", tenant_id
                    )
                    await admin.execute("DELETE FROM events.outbox WHERE tenant_id = $1", tenant_id)
                    await admin.execute(
                        "DELETE FROM core.user_role WHERE tenant_id = $1", tenant_id
                    )
                    await admin.execute("DELETE FROM core.role WHERE tenant_id = $1", tenant_id)
                for uid in (member["user_id"], seller_id, outsider["user_id"]):
                    await admin.execute('DELETE FROM core."user" WHERE id = $1', uid)
                for tenant_id in (member["tenant_id"], outsider["tenant_id"]):
                    await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
                for uid in (member["user_id"], seller_id, outsider["user_id"]):
                    await delete_identity_user(admin, uid)
                await admin.execute(
                    "DELETE FROM meta.record_rule WHERE entity_key IN ($1, $2)", PARENT, TARGET
                )
                await admin.execute(
                    "DELETE FROM meta.permission WHERE entity_key IN ($1, $2)", PARENT, TARGET
                )
                await admin.execute(
                    "DELETE FROM meta.field WHERE entity_key IN ($1, $2)", PARENT, TARGET
                )
                await admin.execute("DELETE FROM meta.entity WHERE key IN ($1, $2)", PARENT, TARGET)
            finally:
                await admin.execute("RESET session_replication_role")
        finally:
            invalidate_all_cached()
            await admin.close()


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
    yield
    await close_pool()


def _app_for(member: dict[str, UUID], roles: tuple[str, ...]) -> FastAPI:
    app = create_app()

    def _override() -> RequestContext:
        return RequestContext(
            user_id=str(member["user_id"]),
            tenant_id=str(member["tenant_id"]),
            roles=roles,
            platform_admin=False,
            principal_type="user",
            scopes=(),
        )

    app.dependency_overrides[get_request_context] = _override
    return app


async def _request(app: FastAPI, method: str, path: str, **kwargs: Any) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.request(method, path, **kwargs)


async def _seed_customers(app: FastAPI) -> list[dict[str, Any]]:
    first = await _request(app, "POST", f"/api/v1/resource/{TARGET}", json={})
    assert first.status_code == 201, first.text
    second = await _request(app, "POST", f"/api/v1/resource/{TARGET}", json={})
    assert second.status_code == 201, second.text
    return [first.json(), second.json()]


async def _seed_tickets(app: FastAPI, customers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    payloads = [
        {
            "status": "Open",
            "urgent": True,
            "customer": customers[0]["id"],
            "opened_on": "2026-01-15",
            "hours": 2,
            "amount": 10.5,
            "channel": "Web",
        },
        {
            "status": "Open",
            "urgent": False,
            "customer": customers[1]["id"],
            "opened_on": "2026-02-10",
            "hours": 4,
            "amount": 20.0,
        },
        {
            "status": "Closed",
            "urgent": True,
            "customer": customers[0]["id"],
            "opened_on": "2026-02-20",
            "closed_at": "2026-02-21T10:00:00Z",
            "hours": 6,
            "amount": 30.0,
        },
    ]
    docs = []
    for payload in payloads:
        created = await _request(app, "POST", f"/api/v1/resource/{PARENT}", json=payload)
        assert created.status_code == 201, created.text
        docs.append(created.json())
    return docs


async def _aggregate(
    app: FastAPI, params: dict[str, Any], time_zone: str = "UTC"
) -> httpx.Response:
    path = f"/api/v1/resource/{PARENT}/aggregate"
    return await _request(app, "GET", path, params=params, headers={"Time-Zone": time_zone})


async def test_count_by_select(aggregate_seed: dict[str, Any]) -> None:
    """Count groups order by value desc; the total covers every row."""
    app = _app_for(aggregate_seed["member"], ("Tenant Admin",))
    customers = await _seed_customers(app)
    await _seed_tickets(app, customers)

    response = await _aggregate(app, {"group_by": "status", "measure": "count"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["groups"] == [
        {"key": "Open", "label": "Open", "value": 2},
        {"key": "Closed", "label": "Closed", "value": 1},
    ]
    assert body["total"] == 3


async def test_each_measure_over_numeric_field(aggregate_seed: dict[str, Any]) -> None:
    """Sum, avg, min and max reduce the numeric field per group."""
    app = _app_for(aggregate_seed["member"], ("Tenant Admin",))
    customers = await _seed_customers(app)
    await _seed_tickets(app, customers)

    by_key = {}
    for measure in ("sum", "avg", "min", "max"):
        response = await _aggregate(
            app, {"group_by": "status", "measure": measure, "field": "hours"}
        )
        assert response.status_code == 200, response.text
        by_key[measure] = {item["key"]: item["value"] for item in response.json()["groups"]}

    assert by_key["sum"] == {"Open": 6, "Closed": 6}
    assert by_key["avg"] == {"Open": 3, "Closed": 6}
    assert by_key["min"] == {"Open": 2, "Closed": 6}
    assert by_key["max"] == {"Open": 4, "Closed": 6}

    total = await _aggregate(app, {"group_by": "status", "measure": "sum", "field": "amount"})
    assert total.json()["total"] == 60.5


async def test_check_grouping_uses_yes_no_labels(aggregate_seed: dict[str, Any]) -> None:
    """Check groups read Yes/No instead of raw booleans."""
    app = _app_for(aggregate_seed["member"], ("Tenant Admin",))
    customers = await _seed_customers(app)
    await _seed_tickets(app, customers)

    response = await _aggregate(app, {"group_by": "urgent"})
    assert response.status_code == 200, response.text
    assert response.json()["groups"] == [
        {"key": "true", "label": "Yes", "value": 2},
        {"key": "false", "label": "No", "value": 1},
    ]


async def test_link_grouping_resolves_target_names(aggregate_seed: dict[str, Any]) -> None:
    """Link groups carry the target document names, keyed by id."""
    app = _app_for(aggregate_seed["member"], ("Tenant Admin",))
    customers = await _seed_customers(app)
    await _seed_tickets(app, customers)

    response = await _aggregate(app, {"group_by": "customer"})
    assert response.status_code == 200, response.text
    groups = {item["key"]: item for item in response.json()["groups"]}
    assert groups[customers[0]["id"]]["value"] == 2
    assert groups[customers[0]["id"]]["label"] == customers[0]["name"]
    assert groups[customers[1]["id"]]["value"] == 1


async def test_date_buckets(aggregate_seed: dict[str, Any]) -> None:
    """Date fields bucket by month by default and accept every bucket."""
    app = _app_for(aggregate_seed["member"], ("Tenant Admin",))
    customers = await _seed_customers(app)
    await _seed_tickets(app, customers)

    default = await _aggregate(app, {"group_by": "opened_on"})
    assert default.status_code == 200, default.text
    # Time axis: oldest bucket first even though February has the larger count.
    assert default.json()["groups"] == [
        {"key": "2026-01-01", "label": "Jan 2026", "value": 1},
        {"key": "2026-02-01", "label": "Feb 2026", "value": 2},
    ]

    day = await _aggregate(app, {"group_by": "opened_on", "bucket": "day"})
    # Chronological even when every bucket ties: oldest first.
    assert [item["key"] for item in day.json()["groups"]] == [
        "2026-01-15",
        "2026-02-10",
        "2026-02-20",
    ]

    week = await _aggregate(app, {"group_by": "opened_on", "bucket": "week"})
    assert week.json()["total"] == 3
    assert all(item["label"].startswith("Week of ") for item in week.json()["groups"])

    year = await _aggregate(app, {"group_by": "opened_on", "bucket": "year"})
    assert year.json()["groups"] == [{"key": "2026-01-01", "label": "2026", "value": 3}]

    bad = await _aggregate(app, {"group_by": "opened_on", "bucket": "fortnight"})
    assert bad.status_code == 400


@pytest.mark.parametrize(
    ("zone", "days", "month"),
    [
        ("UTC", {"2026-02-27": 1, "2026-02-28": 2}, "2026-02-01"),
        ("Europe/Budapest", {"2026-02-27": 1, "2026-03-01": 2}, "2026-03-01"),
        ("Asia/Kolkata", {"2026-02-28": 1, "2026-03-01": 2}, "2026-03-01"),
        # West of UTC a moved date would be the day before.
        ("America/New_York", {"2026-02-27": 1, "2026-02-28": 2}, "2026-02-01"),
    ],
)
async def test_times_are_counted_on_the_day_of_the_person(
    aggregate_seed: dict[str, Any], zone: str, days: dict[str, int], month: str
) -> None:
    """Issue #538: a dashboard counted by the days of UTC. A date stays its day."""
    app = _app_for(aggregate_seed["member"], ("Tenant Admin",))
    for closed_at in ("2026-02-27T19:00:00Z", "2026-02-28T23:10:00Z", "2026-02-28T23:50:00Z"):
        ticket = {"status": "Closed", "closed_at": closed_at, "opened_on": "2026-02-28"}
        created = await _request(app, "POST", f"/api/v1/resource/{PARENT}", json=ticket)
        assert created.status_code == 201, created.text

    async def buckets(field: str, bucket: str) -> dict[str, int]:
        answer = await _aggregate(app, {"group_by": field, "bucket": bucket}, zone)
        assert answer.status_code == 200, answer.text
        return {item["key"]: item["value"] for item in answer.json()["groups"]}

    assert await buckets("closed_at", "day") == days
    assert (await buckets("closed_at", "month"))[month] >= 2
    assert await buckets("opened_on", "day") == {"2026-02-28": 3}


@pytest.mark.parametrize(
    ("zone", "found"),
    [
        ("UTC", ["2026-07-02T21:30", "2026-07-02T23:00"]),
        ("Europe/Budapest", ["2026-07-01T22:30", "2026-07-02T21:30"]),
        ("Asia/Kolkata", ["2026-07-01T22:30"]),
    ],
)
async def test_a_filter_with_a_day_means_the_day_of_the_person(
    aggregate_seed: dict[str, Any], zone: str, found: list[str]
) -> None:
    """From one midnight to the next, on the clock of who asks."""
    app = _app_for(aggregate_seed["member"], ("Tenant Admin",))
    for closed_at in ("2026-07-01T22:30:00Z", "2026-07-02T21:30:00Z", "2026-07-02T23:00:00Z"):
        ticket = {"status": "Closed", "closed_at": closed_at}
        created = await _request(app, "POST", f"/api/v1/resource/{PARENT}", json=ticket)
        assert created.status_code == 201, created.text
    day = {
        "and": [
            {"field": "closed_at", "op": ">=", "value": "2026-07-02"},
            {"field": "closed_at", "op": "<", "value": "2026-07-03"},
        ]
    }
    listed = await _request(
        app,
        "GET",
        f"/api/v1/resource/{PARENT}",
        params={"filters": json.dumps(day)},
        headers={"Time-Zone": zone},
    )
    assert listed.status_code == 200, listed.text
    assert sorted(item["closed_at"][:16] for item in listed.json()["items"]) == found


async def test_limit_folds_the_rest_into_other(aggregate_seed: dict[str, Any]) -> None:
    """Past the cap the tail folds into one Other group; the total is whole."""
    admin = aggregate_seed["admin"]
    tenant_id = aggregate_seed["member"]["tenant_id"]
    app = _app_for(aggregate_seed["member"], ("Tenant Admin",))

    await admin.execute(
        "INSERT INTO t178.ticket (tenant_id, name, status)"
        " SELECT $1, 'T178-CAP-' || g, 'S-' || g FROM generate_series(0, 54) g",
        tenant_id,
    )
    try:
        response = await _aggregate(app, {"group_by": "status", "limit": 50})
        assert response.status_code == 200, response.text
        body = response.json()
        assert len(body["groups"]) == 51
        assert body["groups"][-1] == {
            "key": "__other__",
            "label": "Other",
            "value": 5,
            "other": True,
        }
        assert body["total"] == 55

        over = await _aggregate(app, {"group_by": "status", "limit": 500})
        assert over.status_code == 400
    finally:
        await admin.execute("DELETE FROM t178.ticket WHERE tenant_id = $1", tenant_id)


async def test_hidden_and_unknown_fields_are_400(aggregate_seed: dict[str, Any]) -> None:
    """Permlevel-hidden, unknown and hostile fields never reach SQL."""
    app = _app_for(aggregate_seed["member"], ("Tenant Admin",))
    seller_app = _app_for(
        {
            "tenant_id": aggregate_seed["member"]["tenant_id"],
            "user_id": aggregate_seed["seller_id"],
        },
        ("Sales User",),
    )

    assert (await _aggregate(app, {"group_by": "nosuch"})).status_code == 400
    assert (
        await _aggregate(app, {"group_by": "status; DROP TABLE t178.ticket"})
    ).status_code == 400
    assert (await _aggregate(app, {"group_by": '"status"'})).status_code == 400
    assert (
        await _aggregate(app, {"group_by": "status", "measure": "sum", "field": "status"})
    ).status_code == 400
    assert (await _aggregate(app, {"group_by": "status", "measure": "bogus"})).status_code == 400
    assert (await _aggregate(app, {"group_by": "status", "measure": "sum"})).status_code == 400

    # Count ignores an irrelevant field instead of failing.
    ignored = await _aggregate(app, {"group_by": "status", "measure": "count", "field": "hours"})
    assert ignored.status_code == 200

    # The permlevel-1 channel select is 400 for Sales User, 200 for Admin.
    assert (await _aggregate(seller_app, {"group_by": "channel"})).status_code == 400
    assert (await _aggregate(app, {"group_by": "channel"})).status_code == 200


async def test_grant_record_rules_and_cross_tenant(aggregate_seed: dict[str, Any]) -> None:
    """No grant is 403; record rules scope groups; strangers see nothing."""
    admin = aggregate_seed["admin"]
    tenant_id = aggregate_seed["member"]["tenant_id"]
    app = _app_for(aggregate_seed["member"], ("Tenant Admin",))
    customers = await _seed_customers(app)
    await _seed_tickets(app, customers)
    stranger_app = _app_for(aggregate_seed["outsider"], ("Tenant Admin",))

    norole_app = _app_for(aggregate_seed["member"], ("Visitor",))
    assert (await _aggregate(norole_app, {"group_by": "status"})).status_code == 403

    stranger = await _aggregate(stranger_app, {"group_by": "status"})
    assert stranger.status_code == 200, stranger.text
    assert stranger.json() == {"groups": [], "total": 0}

    await admin.execute(
        "INSERT INTO t178.ticket (id, tenant_id, name, owner_id, status)"
        " VALUES ($1, $2, 'T178-OWN-1', $3, 'Pending')",
        uuid.uuid4(),
        tenant_id,
        aggregate_seed["seller_id"],
    )
    await admin.execute(
        "INSERT INTO meta.record_rule"
        " (entity_key, module, roles, apply_to, filter, is_active)"
        " VALUES ($1, 't178', $2, $3, $4::jsonb, TRUE)",
        PARENT,
        ["Sales User"],
        ["read"],
        json.dumps({"field": "owner_id", "op": "=", "value": "$user.id"}),
    )
    invalidate_all_cached()
    try:
        seller_app = _app_for(
            {"tenant_id": tenant_id, "user_id": aggregate_seed["seller_id"]},
            ("Sales User",),
        )
        seller = await _aggregate(seller_app, {"group_by": "status"})
        assert seller.status_code == 200, seller.text
        assert seller.json()["groups"] == [{"key": "Pending", "label": "Pending", "value": 1}]
        assert seller.json()["total"] == 1

        admin_view = await _aggregate(app, {"group_by": "status"})
        assert admin_view.json()["total"] == 4
    finally:
        await admin.execute("DELETE FROM meta.record_rule WHERE entity_key = $1", PARENT)
        invalidate_all_cached()


async def test_filters_and_empty_and_unknown_entity(aggregate_seed: dict[str, Any]) -> None:
    """The list filters DSL narrows groups; empty tenants get empty groups."""
    app = _app_for(aggregate_seed["member"], ("Tenant Admin",))
    customers = await _seed_customers(app)
    await _seed_tickets(app, customers)

    narrowed = await _aggregate(
        app,
        {
            "group_by": "status",
            "filters": json.dumps({"field": "status", "op": "=", "value": "Open"}),
        },
    )
    assert narrowed.status_code == 200, narrowed.text
    assert narrowed.json() == {
        "groups": [{"key": "Open", "label": "Open", "value": 2}],
        "total": 2,
    }

    bad_filter = await _aggregate(app, {"group_by": "status", "filters": "{oops"})
    assert bad_filter.status_code == 400

    empty_app = _app_for(aggregate_seed["outsider"], ("Tenant Admin",))
    empty = await _aggregate(empty_app, {"group_by": "status"})
    assert empty.json() == {"groups": [], "total": 0}

    unknown = await _request(app, "GET", "/api/v1/resource/nosuch.Widget/aggregate?group_by=x")
    assert unknown.status_code == 404


async def test_null_values_per_measure(aggregate_seed: dict[str, Any]) -> None:
    """Groups without values: sum yields 0, avg/min/max skip the group."""
    app = _app_for(aggregate_seed["member"], ("Tenant Admin",))
    customers = await _seed_customers(app)
    await _seed_tickets(app, customers)
    pending = await _request(
        app, "POST", f"/api/v1/resource/{PARENT}", json={"status": "Pending", "hours": 1}
    )
    assert pending.status_code == 201, pending.text

    seen = {}
    for measure in ("sum", "avg", "min", "max"):
        response = await _aggregate(
            app, {"group_by": "status", "measure": measure, "field": "amount"}
        )
        assert response.status_code == 200, response.text
        body = response.json()
        seen[measure] = (
            {item["key"]: item["value"] for item in body["groups"]},
            body["total"],
        )

    assert seen["sum"] == ({"Open": 30.5, "Closed": 30.0, "Pending": 0}, 60.5)
    assert seen["avg"][0] == {"Open": 15.25, "Closed": 30.0}
    assert seen["avg"][1] == pytest.approx(60.5 / 3)
    assert seen["min"] == ({"Open": 10.5, "Closed": 30.0}, 10.5)
    assert seen["max"] == ({"Open": 20.0, "Closed": 30.0}, 30.0)


async def test_null_tail_folds_consistently(aggregate_seed: dict[str, Any]) -> None:
    """The Other fold and the total follow the same NULL rule as groups."""
    app = _app_for(aggregate_seed["member"], ("Tenant Admin",))
    customers = await _seed_customers(app)
    await _seed_tickets(app, customers)
    pending = await _request(
        app, "POST", f"/api/v1/resource/{PARENT}", json={"status": "Pending", "hours": 1}
    )
    assert pending.status_code == 201, pending.text

    folded_sum = await _aggregate(
        app,
        {"group_by": "status", "measure": "sum", "field": "amount", "limit": 1},
    )
    assert folded_sum.status_code == 200, folded_sum.text
    assert folded_sum.json()["groups"] == [
        {"key": "Open", "label": "Open", "value": 30.5},
        {"key": "__other__", "label": "Other", "value": 30.0, "other": True},
    ]
    assert folded_sum.json()["total"] == 60.5

    folded_avg = await _aggregate(
        app,
        {"group_by": "status", "measure": "avg", "field": "amount", "limit": 1},
    )
    assert folded_avg.status_code == 200, folded_avg.text
    assert folded_avg.json()["groups"] == [
        {"key": "Closed", "label": "Closed", "value": 30.0},
        {"key": "__other__", "label": "Other", "value": 15.25, "other": True},
    ]
    assert folded_avg.json()["total"] == pytest.approx(60.5 / 3)


async def test_date_buckets_keep_most_recent_without_other(
    aggregate_seed: dict[str, Any],
) -> None:
    """Time axes stay chronological: newest buckets win, never an Other point."""
    app = _app_for(aggregate_seed["member"], ("Tenant Admin",))
    customers = await _seed_customers(app)
    await _seed_tickets(app, customers)

    capped = await _aggregate(app, {"group_by": "opened_on", "bucket": "day", "limit": 2})
    assert capped.status_code == 200, capped.text
    body = capped.json()
    assert [item["key"] for item in body["groups"]] == ["2026-02-10", "2026-02-20"]
    assert all("other" not in item for item in body["groups"])
    assert body["total"] == 3

    one = await _aggregate(app, {"group_by": "opened_on", "bucket": "day", "limit": 1})
    assert one.status_code == 200, one.text
    assert [item["key"] for item in one.json()["groups"]] == ["2026-02-20"]
    assert one.json()["total"] == 3

    undated = await _request(
        app, "POST", f"/api/v1/resource/{PARENT}", json={"status": "Open", "hours": 1}
    )
    assert undated.status_code == 201, undated.text
    months = await _aggregate(app, {"group_by": "opened_on"})
    assert months.status_code == 200, months.text
    assert months.json()["groups"][-1] == {"key": None, "label": "Not set", "value": 1}
    assert months.json()["total"] == 4


async def test_link_labels_need_target_read_grant(aggregate_seed: dict[str, Any]) -> None:
    """Without read on the link target, groups fall back to raw ids."""
    admin = aggregate_seed["admin"]
    app = _app_for(aggregate_seed["member"], ("Tenant Admin",))
    customers = await _seed_customers(app)
    await _seed_tickets(app, customers)

    await admin.execute(
        "INSERT INTO meta.permission"
        " (entity_key, role, permlevel, module,"
        "  can_read, can_write, can_create, can_delete, can_submit, can_cancel)"
        " VALUES ($1, 'Link Blind', 0, 't178', TRUE, FALSE, FALSE, FALSE, FALSE, FALSE)",
        PARENT,
    )
    invalidate_all_cached()
    try:
        blind_app = _app_for(aggregate_seed["member"], ("Link Blind",))
        response = await _aggregate(blind_app, {"group_by": "customer"})
        assert response.status_code == 200, response.text
        for item in response.json()["groups"]:
            assert item["label"] == item["key"]
        assert customers[0]["name"] not in response.text
        assert customers[1]["name"] not in response.text
    finally:
        await admin.execute(
            "DELETE FROM meta.permission WHERE entity_key = $1 AND role = 'Link Blind'", PARENT
        )
        invalidate_all_cached()


async def test_link_labels_hide_forbidden_target_rows(aggregate_seed: dict[str, Any]) -> None:
    """Target rows hidden by a record rule keep the raw key as label."""
    admin = aggregate_seed["admin"]
    app = _app_for(aggregate_seed["member"], ("Tenant Admin",))
    customers = await _seed_customers(app)
    await _seed_tickets(app, customers)

    await admin.execute(
        "UPDATE t178.customer SET owner_id = $1 WHERE id = $2",
        aggregate_seed["seller_id"],
        UUID(customers[0]["id"]),
    )
    await admin.execute(
        "INSERT INTO meta.record_rule"
        " (entity_key, module, roles, apply_to, filter, is_active)"
        " VALUES ($1, 't178', $2, $3, $4::jsonb, TRUE)",
        TARGET,
        ["Tenant Admin"],
        ["read"],
        json.dumps({"field": "owner_id", "op": "=", "value": "$user.id"}),
    )
    invalidate_all_cached()
    try:
        response = await _aggregate(app, {"group_by": "customer"})
        assert response.status_code == 200, response.text
        groups = {item["key"]: item for item in response.json()["groups"]}
        assert groups[customers[0]["id"]]["label"] == customers[0]["id"]
        assert groups[customers[1]["id"]]["label"] == customers[1]["name"]
        assert customers[0]["name"] not in response.text
    finally:
        await admin.execute("DELETE FROM meta.record_rule WHERE entity_key = $1", TARGET)
        invalidate_all_cached()


async def test_other_key_cannot_collide_with_real_values(
    aggregate_seed: dict[str, Any],
) -> None:
    """A real 'other' option and the folded tail stay two distinct groups."""
    admin = aggregate_seed["admin"]
    tenant_id = aggregate_seed["member"]["tenant_id"]
    app = _app_for(aggregate_seed["member"], ("Tenant Admin",))

    await admin.execute(
        "INSERT INTO t178.ticket (tenant_id, name, status)"
        " SELECT $1, 'T178-OTH-' || g, 'S-' || g FROM generate_series(0, 50) g",
        tenant_id,
    )
    await admin.execute(
        "INSERT INTO t178.ticket (tenant_id, name, status)"
        " SELECT $1, 'T178-OTH-REAL-' || g, 'other' FROM generate_series(0, 2) g",
        tenant_id,
    )
    try:
        response = await _aggregate(app, {"group_by": "status", "limit": 50})
        assert response.status_code == 200, response.text
        body = response.json()
        assert {item["key"]: item for item in body["groups"]}["other"] == {
            "key": "other",
            "label": "other",
            "value": 3,
        }
        folded = [item for item in body["groups"] if item["key"] == "__other__"]
        assert len(folded) == 1
        assert folded[0] == {
            "key": "__other__",
            "label": "Other",
            "value": 2,
            "other": True,
        }
        assert body["total"] == 54
    finally:
        await admin.execute("DELETE FROM t178.ticket WHERE tenant_id = $1", tenant_id)


def test_openapi_advertises_aggregate_only_with_read() -> None:
    """The per-tenant document gains the aggregate path under read grants."""
    with_read = _entity_paths(PARENT, rights=frozenset({"read"}), submittable=False)
    assert f"/api/v1/resource/{PARENT}/aggregate" in with_read

    without_read = _entity_paths(PARENT, rights=frozenset({"create"}), submittable=False)
    assert f"/api/v1/resource/{PARENT}/aggregate" not in without_read
