"""Read-only fields and field-permission levels on the generic API (issue #274).

``t99.Gauge`` is a neutral scratch entity (see ``scratch.py``) carrying every
combination that matters: a read-only level-0 scalar (``balance``), a
read-only level-1 scalar (``secret``), a writable level-1 scalar (``note``),
a read-only select (``kind``), a computed field (``calc``), a writable table
(``lines``), a read-only table (``locked_lines``), a read-only image
(``photo``), and a read-only column on the child (``weight``). Tenant Admin
holds level 1; Sales User holds level 0 only.

Reads return read-only stored fields under field permissions, while writes
reject them; flat filters and sorts reject names the caller cannot read
(the values would otherwise leak back by bisection).
"""

from __future__ import annotations

import contextlib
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
from erp_core.db import close_pool
from erp_core.deps import RequestContext, get_request_context
from erp_core.metadata.compiler import invalidate_all_cached
from fastapi import FastAPI
from scratch import delete_gauge_rows, drop_gauge, ensure_gauge

ADMIN_DSN = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
)

pytestmark = pytest.mark.db

PARENT = "t99.Gauge"


async def _make_tenant(admin: asyncpg.Connection, tag: str) -> dict[str, Any]:
    """One tenant with a Tenant Admin and a Sales User."""
    tenant_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Gauge {tag}",
        f"g274-{tag}-{tenant_id.hex[:12]}",
    )
    users: dict[str, Any] = {"tenant_id": tenant_id}
    for user_tag, role in (
        ("admin", "Tenant Admin"),
        ("low", "Sales User"),
        ("visitor", "Visitor"),
    ):
        user_id = uuid.uuid4()
        await admin.execute(
            "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
            user_id,
            f"g274-{tag}-{user_tag}-{user_id.hex}@test.example",
        )
        await admin.execute(
            'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
        )
        role_id = await admin.fetchval(
            "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, $3) RETURNING id",
            uuid.uuid4(),
            tenant_id,
            role,
        )
        await admin.execute(
            "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
            tenant_id,
            user_id,
            role_id,
        )
        users[user_tag] = {"tenant_id": tenant_id, "user_id": user_id}
    return users


@pytest_asyncio.fixture
async def gauge() -> AsyncIterator[dict[str, Any]]:
    """Fresh scratch catalog plus one three-role tenant per test."""
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await ensure_gauge(admin)
        tenant = await _make_tenant(admin, uuid.uuid4().hex[:8])
    except BaseException:
        # Setup failures skip the yield teardown below: drop the fixed-name
        # catalog rows and tables best-effort so a retry never trips over
        # residue (tenant/user rows carry random UUIDs and cannot collide).
        with contextlib.suppress(Exception):
            await drop_gauge(admin)
        await admin.close()
        raise
    try:
        yield {"admin": admin, "tenant": tenant}
    finally:
        try:
            await admin.execute("DELETE FROM meta.customization WHERE target = $1", PARENT)
            # Submitted and cancelled rows freeze child writes, so teardown
            # bypasses triggers like the lifecycle suite (tenant-scoped only).
            await admin.execute("SET session_replication_role = 'replica'")
            try:
                await delete_gauge_rows(admin, tenant["tenant_id"])
            finally:
                await admin.execute("RESET session_replication_role")
            await admin.execute(
                "DELETE FROM core.naming_counter WHERE tenant_id = $1", tenant["tenant_id"]
            )
            await admin.execute(
                "DELETE FROM events.outbox WHERE tenant_id = $1", tenant["tenant_id"]
            )
            await admin.execute(
                "DELETE FROM audit.change_log WHERE tenant_id = $1", tenant["tenant_id"]
            )
            await admin.execute(
                "DELETE FROM core.user_role WHERE tenant_id = $1", tenant["tenant_id"]
            )
            await admin.execute("DELETE FROM core.role WHERE tenant_id = $1", tenant["tenant_id"])
            for key in ("admin", "low", "visitor"):
                await admin.execute('DELETE FROM core."user" WHERE id = $1', tenant[key]["user_id"])
                await admin.execute("DELETE FROM auth.users WHERE id = $1", tenant[key]["user_id"])
            await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant["tenant_id"])
        finally:
            await drop_gauge(admin)
            invalidate_all_cached()
            await admin.close()


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
    yield
    await close_pool()


def _app_for(member: dict[str, UUID], role: str) -> FastAPI:
    app = create_app()

    def _override() -> RequestContext:
        return RequestContext(
            user_id=str(member["user_id"]),
            tenant_id=str(member["tenant_id"]),
            roles=(role,),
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


async def _seed_rows(admin: asyncpg.Connection, tenant_id: UUID) -> list[UUID]:
    ids = []
    for title, balance, secret, note in (
        ("alpha", 10, 111, "n1"),
        ("beta", 20, 222, "n2"),
        ("gamma", 30, 333, "n3"),
    ):
        row_id = uuid.uuid4()
        await admin.execute(
            "INSERT INTO t99.gauge (id, tenant_id, name, title, balance, secret, note, kind)"
            " VALUES ($1, $2, $3, $4, $5, $6, $7, 'k')",
            row_id,
            tenant_id,
            f"T99G-{title}",
            title,
            balance,
            secret,
            note,
        )
        ids.append(row_id)
    return ids


def _fields(response: httpx.Response) -> list[str]:
    return [str(error["field"]) for error in response.json().get("errors", [])]


# ---------------------------------------------------------------------------
# Writes reject read-only metadata fields (blocker item 1, test item 5)
# ---------------------------------------------------------------------------


async def test_read_only_table_post_and_patch_are_400(gauge: dict[str, Any]) -> None:
    app = _app_for(gauge["tenant"]["admin"], "Tenant Admin")
    created = await _request(
        app,
        "POST",
        f"/api/v1/resource/{PARENT}",
        json={"title": "t", "locked_lines": [{"label": "sneaky"}]},
    )
    assert created.status_code == 400, created.text
    assert "locked_lines" in _fields(created), created.text
    rows = await gauge["admin"].fetch(
        "SELECT label FROM t99.gauge_line WHERE tenant_id = $1", gauge["tenant"]["tenant_id"]
    )
    assert rows == [], [dict(row) for row in rows]

    seeded = await _seed_rows(gauge["admin"], gauge["tenant"]["tenant_id"])
    patched = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/{PARENT}/{seeded[0]}",
        json={"version": 1, "locked_lines": [{"label": "changed"}]},
    )
    assert patched.status_code == 400, patched.text
    assert "locked_lines" in _fields(patched), patched.text
    rows = await gauge["admin"].fetch(
        "SELECT label FROM t99.gauge_line WHERE tenant_id = $1", gauge["tenant"]["tenant_id"]
    )
    assert rows == [], [dict(row) for row in rows]


async def test_tenant_locked_table_post_is_400(gauge: dict[str, Any]) -> None:
    """A tenant locking `lines` read-only through the shipped API is enforced."""
    app = _app_for(gauge["tenant"]["admin"], "Tenant Admin")
    override = await _request(
        app,
        "POST",
        f"/api/v1/meta/{PARENT}/property-overrides",
        json={"field": "lines", "property": "read_only", "value": True},
    )
    assert override.status_code == 201, override.text
    try:
        created = await _request(
            app,
            "POST",
            f"/api/v1/resource/{PARENT}",
            json={"title": "t", "lines": [{"label": "forced"}]},
        )
        assert created.status_code == 400, created.text
        assert "lines" in _fields(created), created.text
    finally:
        await gauge["admin"].execute("DELETE FROM meta.customization WHERE target = $1", PARENT)
        invalidate_all_cached()


async def test_read_only_scalars_selects_virtuals_and_attachments_are_400(
    gauge: dict[str, Any],
) -> None:
    app = _app_for(gauge["tenant"]["admin"], "Tenant Admin")
    bodies: tuple[dict[str, Any], ...] = (
        {"title": "x", "balance": 5},
        {"title": "x", "secret": 5},
        {"title": "x", "kind": "evil"},
        {"title": "x", "calc": 5},
        {"title": "x", "photo": str(uuid.uuid4())},
    )
    for body in bodies:
        created = await _request(app, "POST", f"/api/v1/resource/{PARENT}", json=body)
        assert created.status_code == 400, (body, created.text)

    seeded = await _seed_rows(gauge["admin"], gauge["tenant"]["tenant_id"])
    patches: tuple[dict[str, Any], ...] = (
        {"version": 1, "balance": 5},
        {"version": 1, "secret": 5},
        {"version": 1, "photo": str(uuid.uuid4())},
        {"version": 1, "photo": None},
    )
    for body in patches:
        patched = await _request(app, "PATCH", f"/api/v1/resource/{PARENT}/{seeded[0]}", json=body)
        assert patched.status_code == 400, (body, patched.text)


async def test_read_only_child_column_is_400_and_omitted_columns_survive(
    gauge: dict[str, Any],
) -> None:
    app = _app_for(gauge["tenant"]["admin"], "Tenant Admin")
    created = await _request(
        app,
        "POST",
        f"/api/v1/resource/{PARENT}",
        json={"title": "t", "lines": [{"label": "ok", "weight": 9}]},
    )
    assert created.status_code == 400, created.text

    # A row sent without the read-only column keeps its stored value on rename.
    created = await _request(
        app, "POST", f"/api/v1/resource/{PARENT}", json={"title": "t", "lines": [{"label": "ok"}]}
    )
    assert created.status_code == 201, created.text
    document_id = created.json()["id"]
    await gauge["admin"].execute(
        "UPDATE t99.gauge_line SET weight = 7 WHERE parent_id = $1", UUID(document_id)
    )
    stored = await _request(app, "GET", f"/api/v1/resource/{PARENT}/{document_id}")
    assert stored.status_code == 200, stored.text
    assert stored.json()["lines"][0]["weight"] == 7, stored.text
    line_id = stored.json()["lines"][0]["id"]
    renamed = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/{PARENT}/{document_id}",
        json={"version": 1, "lines": [{"id": line_id, "label": "renamed"}]},
    )
    assert renamed.status_code == 200, renamed.text
    reread = await _request(app, "GET", f"/api/v1/resource/{PARENT}/{document_id}")
    assert reread.json()["lines"][0]["weight"] == 7, reread.text


# ---------------------------------------------------------------------------
# Reads honor field permissions; filters and sorts gate on them
# ---------------------------------------------------------------------------


async def test_level1_fields_hidden_in_list_and_get(gauge: dict[str, Any]) -> None:
    await _seed_rows(gauge["admin"], gauge["tenant"]["tenant_id"])
    low = _app_for(gauge["tenant"]["low"], "Sales User")
    admin_app = _app_for(gauge["tenant"]["admin"], "Tenant Admin")

    listed = await _request(low, "GET", f"/api/v1/resource/{PARENT}", params={"order_by": "title"})
    assert listed.status_code == 200, listed.text
    rows = {item["title"]: item for item in listed.json()["items"]}
    row = rows["alpha"]
    assert str(row["balance"]) == "10", row
    assert "secret" not in row and "note" not in row, row

    document_id = rows["alpha"]["id"]
    got = await _request(low, "GET", f"/api/v1/resource/{PARENT}/{document_id}")
    assert got.status_code == 200, got.text
    assert str(got.json()["balance"]) == "10", got.text
    assert "secret" not in got.json() and "note" not in got.json(), got.text

    seen = await _request(admin_app, "GET", f"/api/v1/resource/{PARENT}/{document_id}")
    assert seen.status_code == 200, seen.text
    assert str(seen.json()["secret"]) == "111", seen.text
    assert seen.json()["note"] == "n1", seen.text


async def test_level1_fields_in_field_selection(gauge: dict[str, Any]) -> None:
    await _seed_rows(gauge["admin"], gauge["tenant"]["tenant_id"])
    low = _app_for(gauge["tenant"]["low"], "Sales User")

    selected = await _request(
        low,
        "GET",
        f"/api/v1/resource/{PARENT}",
        params={"fields": "secret,balance,title", "order_by": "title"},
    )
    assert selected.status_code == 200, selected.text
    rows = {item["title"]: item for item in selected.json()["items"]}
    row = rows["alpha"]
    assert "secret" not in row and str(row["balance"]) == "10", row

    document_id = row["id"]
    got = await _request(
        low, "GET", f"/api/v1/resource/{PARENT}/{document_id}", params={"fields": "secret,balance"}
    )
    assert got.status_code == 200, got.text
    assert "secret" not in got.json() and str(got.json()["balance"]) == "10", got.text


async def test_computed_field_selection_is_400(gauge: dict[str, Any]) -> None:
    await _seed_rows(gauge["admin"], gauge["tenant"]["tenant_id"])
    admin_app = _app_for(gauge["tenant"]["admin"], "Tenant Admin")
    listed = await _request(admin_app, "GET", f"/api/v1/resource/{PARENT}")
    document_id = listed.json()["items"][0]["id"]

    selected = await _request(
        admin_app, "GET", f"/api/v1/resource/{PARENT}", params={"fields": "calc"}
    )
    assert selected.status_code == 400, selected.text
    got = await _request(
        admin_app, "GET", f"/api/v1/resource/{PARENT}/{document_id}", params={"fields": "calc"}
    )
    assert got.status_code == 400, got.text


async def test_hidden_fields_rejected_in_flat_filters(gauge: dict[str, Any]) -> None:
    await _seed_rows(gauge["admin"], gauge["tenant"]["tenant_id"])
    low = _app_for(gauge["tenant"]["low"], "Sales User")
    admin_app = _app_for(gauge["tenant"]["admin"], "Tenant Admin")

    hidden = await _request(
        low,
        "GET",
        f"/api/v1/resource/{PARENT}",
        params={"filters": json.dumps({"field": "secret", "op": ">", "value": "150"})},
    )
    assert hidden.status_code == 400, hidden.text
    assert "secret" in _fields(hidden), hidden.text

    hidden_note = await _request(
        low,
        "GET",
        f"/api/v1/resource/{PARENT}",
        params={"filters": json.dumps({"field": "note", "op": "=", "value": "n1"})},
    )
    assert hidden_note.status_code == 400, hidden_note.text

    visible = await _request(
        low,
        "GET",
        f"/api/v1/resource/{PARENT}",
        params={"filters": json.dumps({"field": "balance", "op": ">", "value": "15"})},
    )
    assert visible.status_code == 200, visible.text
    assert len(visible.json()["items"]) == 2, visible.text

    allowed = await _request(
        admin_app,
        "GET",
        f"/api/v1/resource/{PARENT}",
        params={"filters": json.dumps({"field": "secret", "op": ">", "value": "150"})},
    )
    assert allowed.status_code == 200, allowed.text
    assert len(allowed.json()["items"]) == 2, allowed.text


async def test_hidden_fields_rejected_in_sort(gauge: dict[str, Any]) -> None:
    await _seed_rows(gauge["admin"], gauge["tenant"]["tenant_id"])
    low = _app_for(gauge["tenant"]["low"], "Sales User")
    admin_app = _app_for(gauge["tenant"]["admin"], "Tenant Admin")

    for order_by in ("-secret", "-note"):
        refused = await _request(
            low, "GET", f"/api/v1/resource/{PARENT}", params={"order_by": order_by}
        )
        assert refused.status_code == 400, (order_by, refused.text)

    ordered = await _request(
        low, "GET", f"/api/v1/resource/{PARENT}", params={"order_by": "-balance"}
    )
    assert ordered.status_code == 200, ordered.text
    assert [item["title"] for item in ordered.json()["items"]] == ["gamma", "beta", "alpha"]

    allowed = await _request(
        admin_app, "GET", f"/api/v1/resource/{PARENT}", params={"order_by": "-secret"}
    )
    assert allowed.status_code == 200, allowed.text
    assert [item["title"] for item in allowed.json()["items"]] == ["gamma", "beta", "alpha"]


async def test_hidden_fields_hidden_in_aggregates_and_search(gauge: dict[str, Any]) -> None:
    await _seed_rows(gauge["admin"], gauge["tenant"]["tenant_id"])
    low = _app_for(gauge["tenant"]["low"], "Sales User")
    admin_app = _app_for(gauge["tenant"]["admin"], "Tenant Admin")

    refused = await _request(
        low,
        "GET",
        f"/api/v1/resource/{PARENT}/aggregate",
        params={"measure": "sum", "field": "secret", "group_by": "kind"},
    )
    assert refused.status_code == 400, refused.text

    allowed = await _request(
        admin_app,
        "GET",
        f"/api/v1/resource/{PARENT}/aggregate",
        params={"measure": "sum", "field": "secret", "group_by": "kind"},
    )
    assert allowed.status_code == 200, allowed.text

    visible = await _request(
        low,
        "GET",
        f"/api/v1/resource/{PARENT}/aggregate",
        params={"measure": "sum", "field": "balance", "group_by": "kind"},
    )
    assert visible.status_code == 200, visible.text

    found = await _request(low, "GET", f"/api/v1/resource/{PARENT}/search", params={"q": "alpha"})
    assert found.status_code == 200, found.text
    assert "secret" not in json.dumps(found.json()), found.text


async def test_submitted_table_patch_with_allow_on_submit(gauge: dict[str, Any]) -> None:
    """A writable table flagged allow_on_submit passes the frozen gate when submitted.

    Child rows of submitted documents stay frozen at the database trigger,
    so the PATCH still fails — but it must fail at the trigger, not with a
    "frozen after submit" field error (the round-3 regression rejected it
    at the gate). A non-allow_on_submit field keeps the frozen error.
    """
    admin = gauge["admin"]
    await admin.execute("UPDATE meta.entity SET is_submittable = TRUE WHERE key = $1", PARENT)
    await admin.execute(
        "UPDATE meta.field SET allow_on_submit = TRUE"
        " WHERE entity_key = $1 AND fieldname = 'lines'",
        PARENT,
    )
    invalidate_all_cached()
    app = _app_for(gauge["tenant"]["admin"], "Tenant Admin")
    try:
        created = await _request(
            app,
            "POST",
            f"/api/v1/resource/{PARENT}",
            json={"title": "t", "lines": [{"label": "a"}]},
        )
        assert created.status_code == 201, created.text
        document_id = created.json()["id"]
        submitted = await _request(
            app,
            "POST",
            f"/api/v1/resource/{PARENT}/{document_id}/actions/submit",
            json={"version": 1},
        )
        assert submitted.status_code == 200, submitted.text
        stored = await _request(app, "GET", f"/api/v1/resource/{PARENT}/{document_id}")
        assert stored.status_code == 200, stored.text
        line_id = stored.json()["lines"][0]["id"]
        patched = await _request(
            app,
            "PATCH",
            f"/api/v1/resource/{PARENT}/{document_id}",
            json={"version": 2, "lines": [{"id": line_id, "label": "a"}, {"label": "b"}]},
        )
        assert patched.status_code == 400, patched.text
        assert "frozen after submit" not in patched.text, patched.text
        frozen = await _request(
            app,
            "PATCH",
            f"/api/v1/resource/{PARENT}/{document_id}",
            json={"version": 2, "title": "renamed"},
        )
        assert frozen.status_code == 400, frozen.text
        assert "frozen after submit" in frozen.text, frozen.text
    finally:
        await admin.execute("UPDATE meta.entity SET is_submittable = FALSE WHERE key = $1", PARENT)
        await admin.execute(
            "UPDATE meta.field SET allow_on_submit = FALSE"
            " WHERE entity_key = $1 AND fieldname = 'lines'",
            PARENT,
        )
        invalidate_all_cached()


async def test_share_only_user_can_filter_and_sort_level0(gauge: dict[str, Any]) -> None:
    """A share opens level-0 fields for filters/sorts outside any role grant."""
    admin_app = _app_for(gauge["tenant"]["admin"], "Tenant Admin")
    visitor_app = _app_for(gauge["tenant"]["visitor"], "Visitor")
    created = await _request(
        admin_app, "POST", f"/api/v1/resource/{PARENT}", json={"title": "shared"}
    )
    assert created.status_code == 201, created.text
    document_id = created.json()["id"]
    shared = await _request(
        admin_app,
        "POST",
        "/api/v1/shares",
        json={
            "entity_key": PARENT,
            "document_id": document_id,
            "shared_with_user_id": str(gauge["tenant"]["visitor"]["user_id"]),
        },
    )
    assert shared.status_code == 201, shared.text

    filtered = await _request(
        visitor_app,
        "GET",
        f"/api/v1/resource/{PARENT}",
        params={"filters": json.dumps({"field": "title", "op": "=", "value": "shared"})},
    )
    assert filtered.status_code == 200, filtered.text
    assert [item["id"] for item in filtered.json()["items"]] == [document_id]

    ordered = await _request(
        visitor_app, "GET", f"/api/v1/resource/{PARENT}", params={"order_by": "title"}
    )
    assert ordered.status_code == 200, ordered.text

    hidden = await _request(
        visitor_app,
        "GET",
        f"/api/v1/resource/{PARENT}",
        params={"filters": json.dumps({"field": "secret", "op": ">", "value": "1"})},
    )
    assert hidden.status_code == 400, hidden.text
