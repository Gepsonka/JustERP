"""Workflow engine API tests: transitions, guards and tenant workflows (issue #44).

Runs against the shared local database with per-test tenants; everything
seeded is deleted afterwards. The scratch ``t99.Widget`` entity carries a
purchase-order-style approval flow (Draft, Pending Approval, Approved,
Rejected, Cancelled) installed directly into ``meta.workflow``, because
there is no purchasing module in v0 — neutral ``test.*`` entities only.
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
from erp_core.outbox import OUTBOX_CHANNEL
from erp_core.testing import create_identity_user, delete_identity_user, record_published
from erp_core.testing.identity import identity_connection
from fastapi import FastAPI
from scratch import (
    disable_modules,
    drop_widget,
    enable_modules,
    ensure_widget,
)

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")

pytestmark = pytest.mark.db

WIDGET = "t99.Widget"

WORKFLOW: dict[str, Any] = {
    "workflow": "Widget Approval",
    "entity": WIDGET,
    "states": [
        {
            "name": "Draft",
            "docstatus": 0,
            "edit_roles": ["Purchase User", "Purchase Manager", "Tenant Admin"],
            "read_only": ["email"],
        },
        {
            "name": "Pending Approval",
            "docstatus": 0,
            "edit_roles": [],
            "sla_hours": 4,
        },
        {"name": "Approved", "docstatus": 1, "style": "success"},
        {
            "name": "Rejected",
            "docstatus": 0,
            "edit_roles": ["Purchase User"],
        },
        {"name": "Cancelled", "docstatus": 2, "style": "danger"},
    ],
    "transitions": [
        {
            "name": "Submit for Approval",
            "from": "Draft",
            "to": "Pending Approval",
            "roles": ["Purchase User", "Tenant Admin"],
        },
        {
            "name": "Approve",
            "from": "Pending Approval",
            "to": "Approved",
            "roles": ["Purchase Manager", "Tenant Admin"],
            "condition": "doc.status == 'Active'",
        },
        {
            "name": "Reject",
            "from": "Pending Approval",
            "to": "Rejected",
            "roles": ["Purchase Manager", "Tenant Admin"],
            "require_comment": True,
        },
        {
            "name": "Cancel",
            "from": "Approved",
            "to": "Cancelled",
            "roles": ["Purchase Manager", "Tenant Admin"],
        },
    ],
}


async def _make_member(admin: asyncpg.Connection, tag: str, roles: list[str]) -> dict[str, Any]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    email = f"wf44api-{tag}-{user_id.hex}@test.example"
    slug = f"wf44-{tag}-{tenant_id.hex[:12]}"
    await create_identity_user(admin, user_id, email)
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Workflow {tag}",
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
    return {"tenant_id": tenant_id, "user_id": user_id, "roles": roles}


async def _add_user(
    admin: asyncpg.Connection, tenant_id: UUID, tag: str, role: str
) -> dict[str, UUID]:
    user_id = uuid.uuid4()
    await create_identity_user(admin, user_id, f"wf44api-{tag}-{user_id.hex}@test.example")
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)',
        user_id,
        tenant_id,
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
    return {"tenant_id": tenant_id, "user_id": user_id}


@pytest_asyncio.fixture
async def members() -> AsyncIterator[dict[str, Any]]:
    admin = await asyncpg.connect(ADMIN_DSN)
    await _scrub_leftovers(admin)
    await ensure_widget(admin)
    tenant = await _make_member(admin, "shop", ["Tenant Admin"])
    tenant_id = tenant["tenant_id"]
    purchaser = await _add_user(admin, tenant_id, "purchaser", "Purchase User")
    manager = await _add_user(admin, tenant_id, "manager", "Purchase Manager")
    visitor = await _add_user(admin, tenant_id, "visitor", "Visitor")
    await enable_modules(admin, tenant_id)
    # Tenant Admin already holds full scratch grants; add the workflow roles.
    for role in ("Purchase User", "Purchase Manager"):
        await admin.execute(
            "INSERT INTO meta.permission"
            " (entity_key, role, permlevel, module,"
            "  can_read, can_write, can_create, can_delete, can_submit, can_cancel)"
            " VALUES ($1, $2, 0, 't99', TRUE, TRUE, TRUE, FALSE, FALSE, FALSE)",
            WIDGET,
            role,
        )
    await admin.execute(
        "INSERT INTO meta.workflow (entity_key, module, name, definition)"
        " VALUES ($1, 't99', $2, $3::jsonb)"
        " ON CONFLICT (entity_key) DO UPDATE SET module = 't99', name = $2,"
        "  definition = $3::jsonb, is_active = true, updated_at = now()",
        WIDGET,
        WORKFLOW["workflow"],
        json.dumps(WORKFLOW),
    )
    invalidate_all_cached()
    users = {
        "admin": {"tenant_id": tenant_id, "user_id": tenant["user_id"]},
        "purchaser": purchaser,
        "manager": manager,
        "visitor": visitor,
    }
    try:
        yield {"tenant_id": tenant_id, "users": users}
    finally:
        try:
            await admin.execute("SET session_replication_role = 'replica'")
            try:
                for table in (
                    "t99.widget",
                    "core.company",
                    "core.naming_counter",
                    "core.comment",
                    "core.workflow_sla_breach",
                    "audit.change_log",
                    "events.outbox",
                    "core.user_role",
                    "core.role",
                ):
                    await admin.execute(f"DELETE FROM {table} WHERE tenant_id = $1", tenant_id)
                for uid in (
                    tenant["user_id"],
                    purchaser["user_id"],
                    manager["user_id"],
                    visitor["user_id"],
                ):
                    await admin.execute('DELETE FROM core."user" WHERE id = $1', uid)
                await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
                for uid in (
                    tenant["user_id"],
                    purchaser["user_id"],
                    manager["user_id"],
                    visitor["user_id"],
                ):
                    await delete_identity_user(admin, uid)
                await admin.execute(
                    "DELETE FROM meta.permission WHERE entity_key = $1 AND role LIKE 'Purchase%'",
                    WIDGET,
                )
                await disable_modules(admin, tenant_id)
            finally:
                await admin.execute("RESET session_replication_role")
        finally:
            await admin.execute("DELETE FROM meta.workflow WHERE entity_key = $1", WIDGET)
            await drop_widget(admin)
            invalidate_all_cached()
            await admin.close()


async def _scrub_leftovers(admin: asyncpg.Connection) -> None:
    """Remove leftovers from a crashed setup so the suite self-heals.

    Fixture teardown only runs past ``yield``; when setup itself fails
    (as it did while this suite was written) the scratch table, catalog
    rows and tenants stay behind and poison the next run. Best effort:
    never fail the new setup because an old one died.
    """
    await admin.execute("SET session_replication_role = 'replica'")
    try:
        tenants = await admin.fetch("SELECT id FROM core.tenant WHERE slug LIKE 'wf44-%'")
        for row in tenants:
            tenant_id = row["id"]
            for table in (
                "t99.widget",
                "core.company",
                "core.naming_counter",
                "core.comment",
                "core.workflow_sla_breach",
                "audit.change_log",
                "events.outbox",
                "core.user_role",
                "core.role",
            ):
                with contextlib.suppress(Exception):
                    await admin.execute(f"DELETE FROM {table} WHERE tenant_id = $1", tenant_id)
            await admin.execute('DELETE FROM core."user" WHERE active_tenant_id = $1', tenant_id)
            await admin.execute("DELETE FROM meta.tenant_module WHERE tenant_id = $1", tenant_id)
            await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
        async with identity_connection(admin) as identity:
            await identity.execute("DELETE FROM identity.\"user\" WHERE email LIKE 'wf44api-%'")
        await admin.execute("DELETE FROM meta.workflow WHERE entity_key = $1", WIDGET)
        with contextlib.suppress(Exception):
            await drop_widget(admin)
    finally:
        await admin.execute("RESET session_replication_role")
    invalidate_all_cached()


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
    yield
    await close_pool()


def _ctx_for(member: dict[str, UUID], roles: tuple[str, ...]) -> RequestContext:
    return RequestContext(
        user_id=str(member["user_id"]),
        tenant_id=str(member["tenant_id"]),
        roles=roles,
        platform_admin=False,
        principal_type="user",
        scopes=(),
    )


def _app_for(member: dict[str, UUID], roles: tuple[str, ...]) -> FastAPI:
    app = create_app()

    def _override() -> RequestContext:
        return _ctx_for(member, roles)

    app.dependency_overrides[get_request_context] = _override
    return app


async def _request(app: FastAPI, method: str, path: str, **kwargs: Any) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.request(method, path, **kwargs)


async def _admin_conn() -> asyncpg.Connection:
    return await asyncpg.connect(ADMIN_DSN)


async def _create_widget(app: FastAPI, **fields: Any) -> Any:
    payload = {"widget_name": "Acme BV", **fields}
    created = await _request(app, "POST", f"/api/v1/resource/{WIDGET}", json=payload)
    assert created.status_code == 201, created.text
    return created.json()


async def _transition(
    app: FastAPI, doc_id: str, action: str, version: int, **extra: Any
) -> httpx.Response:
    return await _request(
        app,
        "POST",
        f"/api/v1/resource/{WIDGET}/{doc_id}/actions/{action}",
        json={"version": version, **extra},
    )


async def _outbox(admin: asyncpg.Connection, tenant_id: UUID, doc_id: str) -> list[str]:
    rows = await admin.fetch(
        "SELECT event_type FROM events.outbox WHERE tenant_id = $1 AND document_id = $2",
        tenant_id,
        UUID(doc_id),
    )
    return [str(row["event_type"]) for row in rows]


async def test_create_starts_in_initial_state(members: dict[str, Any]) -> None:
    """A new document starts in the workflow's initial state."""
    app = _app_for(members["users"]["admin"], ("Tenant Admin",))
    doc = await _create_widget(app)
    assert doc["workflow_state"] == "Draft"
    assert doc["docstatus"] == 0


async def test_happy_path_submit_approve_cancel(members: dict[str, Any]) -> None:
    """Draft -> Pending -> Approved -> Cancelled with hooks and events."""
    admin = await _admin_conn()
    try:
        purchaser = _app_for(members["users"]["purchaser"], ("Purchase User",))
        manager = _app_for(members["users"]["manager"], ("Purchase Manager",))
        doc = await _create_widget(purchaser, phone="010-123", status="Active")
        pending = await _transition(purchaser, doc["id"], "Submit for Approval", doc["version"])
        assert pending.status_code == 200, pending.text
        assert pending.json()["workflow_state"] == "Pending Approval"
        assert pending.json()["docstatus"] == 0
        events = await _outbox(admin, members["tenant_id"], doc["id"])
        assert f"{WIDGET}.workflow.Pending Approval" in events
        assert f"{WIDGET}.workflow.transition" in events
        approved = await _transition(manager, doc["id"], "Approve", pending.json()["version"])
        assert approved.status_code == 200, approved.text
        assert approved.json()["workflow_state"] == "Approved"
        assert approved.json()["docstatus"] == 1
        events = await _outbox(admin, members["tenant_id"], doc["id"])
        assert f"{WIDGET}.workflow.Approved" in events
        assert f"{WIDGET}.submitted" in events
        cancelled = await _transition(manager, doc["id"], "Cancel", approved.json()["version"])
        assert cancelled.status_code == 200, cancelled.text
        assert cancelled.json()["workflow_state"] == "Cancelled"
        assert cancelled.json()["docstatus"] == 2
        events = await _outbox(admin, members["tenant_id"], doc["id"])
        assert f"{WIDGET}.cancelled" in events
    finally:
        await admin.close()


async def test_role_denied(members: dict[str, Any]) -> None:
    """A caller without a listed role gets 403, not a state change."""
    purchaser = _app_for(members["users"]["purchaser"], ("Purchase User",))
    doc = await _create_widget(purchaser, phone="010-123")
    pending = await _transition(purchaser, doc["id"], "Submit for Approval", doc["version"])
    assert pending.status_code == 200, pending.text
    refused = await _transition(purchaser, doc["id"], "Approve", pending.json()["version"])
    assert refused.status_code == 403, refused.text
    reread = await _request(purchaser, "GET", f"/api/v1/resource/{WIDGET}/{doc['id']}")
    assert reread.json()["workflow_state"] == "Pending Approval"


async def test_condition_false(members: dict[str, Any]) -> None:
    """Approve needs an Active status; the Lead default is 400."""
    purchaser = _app_for(members["users"]["purchaser"], ("Purchase User",))
    manager = _app_for(members["users"]["manager"], ("Purchase Manager",))
    doc = await _create_widget(purchaser)
    pending = await _transition(purchaser, doc["id"], "Submit for Approval", doc["version"])
    assert pending.status_code == 200, pending.text
    refused = await _transition(manager, doc["id"], "Approve", pending.json()["version"])
    assert refused.status_code == 400, refused.text
    assert "condition" in refused.text


async def test_require_comment(members: dict[str, Any]) -> None:
    """Reject needs a comment; the comment is stored through comments."""
    purchaser = _app_for(members["users"]["purchaser"], ("Purchase User",))
    manager = _app_for(members["users"]["manager"], ("Purchase Manager",))
    doc = await _create_widget(purchaser, phone="010-123", status="Active")
    pending = await _transition(purchaser, doc["id"], "Submit for Approval", doc["version"])
    assert pending.status_code == 200, pending.text
    missing = await _transition(manager, doc["id"], "Reject", pending.json()["version"])
    assert missing.status_code == 400, missing.text
    rejected = await _transition(
        manager, doc["id"], "Reject", pending.json()["version"], comment="Too expensive"
    )
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["workflow_state"] == "Rejected"
    listed = await _request(manager, "GET", f"/api/v1/resource/{WIDGET}/{doc['id']}/comments")
    assert listed.status_code == 200, listed.text
    assert any("Too expensive" in item["body"] for item in listed.json()["items"])


async def test_stale_version_conflicts(members: dict[str, Any]) -> None:
    """Transitions carry the optimistic lock: a stale version is 409."""
    purchaser = _app_for(members["users"]["purchaser"], ("Purchase User",))
    doc = await _create_widget(purchaser)
    stale = await _transition(purchaser, doc["id"], "Submit for Approval", doc["version"] + 5)
    assert stale.status_code == 409, stale.text


async def test_wrong_state_rejected(members: dict[str, Any]) -> None:
    """Approve from Draft is 400: the transition needs Pending Approval."""
    purchaser = _app_for(members["users"]["purchaser"], ("Purchase User",))
    manager = _app_for(members["users"]["manager"], ("Purchase Manager",))
    doc = await _create_widget(purchaser)
    refused = await _transition(manager, doc["id"], "Approve", doc["version"])
    assert refused.status_code == 400, refused.text


async def test_outdated_version_conflicts_before_the_state(members: dict[str, Any]) -> None:
    """The loser of a race hears 409, not that its transition is invalid (#404)."""
    purchaser = _app_for(members["users"]["purchaser"], ("Purchase User",))
    manager = _app_for(members["users"]["manager"], ("Purchase Manager",))
    doc = await _create_widget(purchaser, status="Active")
    pending = await _transition(purchaser, doc["id"], "Submit for Approval", doc["version"])
    assert pending.status_code == 200, pending.text
    approved = await _transition(manager, doc["id"], "Approve", pending.json()["version"])
    assert approved.status_code == 200, approved.text
    outdated, current = pending.json()["version"], approved.json()["version"]

    late = await _transition(manager, doc["id"], "Approve", outdated)
    assert late.status_code == 409, late.text
    assert late.json()["details"]["current_version"] == current
    invalid = await _transition(manager, doc["id"], "Approve", current)
    assert invalid.status_code == 400, invalid.text
    assert invalid.json()["errors"][0]["field"] == "action"

    # Without a role for Approve, neither answer is available.
    for version in (outdated, current):
        refused = await _transition(purchaser, doc["id"], "Approve", version)
        assert refused.status_code == 403, refused.text


async def test_outdated_version_conflicts_before_the_condition(members: dict[str, Any]) -> None:
    """An unmet condition is only judged for the current version (#404)."""
    purchaser = _app_for(members["users"]["purchaser"], ("Purchase User",))
    manager = _app_for(members["users"]["manager"], ("Purchase Manager",))
    doc = await _create_widget(purchaser)
    pending = await _transition(purchaser, doc["id"], "Submit for Approval", doc["version"])
    assert pending.status_code == 200, pending.text

    late = await _transition(manager, doc["id"], "Approve", doc["version"])
    assert late.status_code == 409, late.text
    assert late.json()["details"]["current_version"] == pending.json()["version"]


async def test_unusable_version_is_reported_after_the_state(members: dict[str, Any]) -> None:
    """A missing or malformed version is never read as an outdated one."""
    purchaser = _app_for(members["users"]["purchaser"], ("Purchase User",))
    manager = _app_for(members["users"]["manager"], ("Purchase Manager",))
    doc = await _create_widget(purchaser, status="Active")
    pending = await _transition(purchaser, doc["id"], "Submit for Approval", doc["version"])
    assert pending.status_code == 200, pending.text
    base = f"/api/v1/resource/{WIDGET}/{doc['id']}/actions"
    bodies: tuple[dict[str, Any], ...] = ({}, {"version": "1"}, {"version": True}, {"version": 1.0})

    for body in bodies:
        # The transition fits the state: the version is the complaint ...
        fits = await _request(manager, "POST", f"{base}/Approve", json=body)
        assert fits.status_code == 400, (body, fits.text)
        assert fits.json()["errors"][0]["field"] == "version", body
        # ... and it does not: the state is.
        unfit = await _request(purchaser, "POST", f"{base}/Submit for Approval", json=body)
        assert unfit.status_code == 400, (body, unfit.text)
        assert unfit.json()["errors"][0]["field"] == "action", body


async def test_unknown_action_is_404(members: dict[str, Any]) -> None:
    """Unknown actions stay 404, like unknown lifecycle actions."""
    purchaser = _app_for(members["users"]["purchaser"], ("Purchase User",))
    doc = await _create_widget(purchaser)
    missing = await _transition(purchaser, doc["id"], "Launch", doc["version"])
    assert missing.status_code == 404, missing.text


async def test_direct_workflow_state_write_rejected(members: dict[str, Any]) -> None:
    """PATCH, create and import never write workflow_state directly."""
    purchaser = _app_for(members["users"]["purchaser"], ("Purchase User",))
    doc = await _create_widget(purchaser)
    patched = await _request(
        purchaser,
        "PATCH",
        f"/api/v1/resource/{WIDGET}/{doc['id']}",
        json={"version": doc["version"], "workflow_state": "Approved"},
    )
    assert patched.status_code == 400, patched.text
    assert "workflow_state" in patched.text
    created = await _request(
        purchaser,
        "POST",
        f"/api/v1/resource/{WIDGET}",
        json={"widget_name": "X", "workflow_state": "Approved"},
    )
    assert created.status_code == 400, created.text
    assert "workflow_state" in created.text


async def test_edit_rights_per_state(members: dict[str, Any]) -> None:
    """Pending Approval locks every edit; Draft locks the read-only email."""
    purchaser = _app_for(members["users"]["purchaser"], ("Purchase User",))
    manager = _app_for(members["users"]["manager"], ("Purchase Manager",))
    doc = await _create_widget(purchaser)
    locked = await _request(
        purchaser,
        "PATCH",
        f"/api/v1/resource/{WIDGET}/{doc['id']}",
        json={"version": doc["version"], "email": "a@example.com"},
    )
    assert locked.status_code == 400, locked.text
    assert "read-only" in locked.text
    noted = await _request(
        purchaser,
        "PATCH",
        f"/api/v1/resource/{WIDGET}/{doc['id']}",
        json={"version": doc["version"], "notes": "hello"},
    )
    assert noted.status_code == 200, noted.text
    pending = await _transition(
        purchaser, doc["id"], "Submit for Approval", noted.json()["version"]
    )
    assert pending.status_code == 200, pending.text
    frozen = await _request(
        manager,
        "PATCH",
        f"/api/v1/resource/{WIDGET}/{doc['id']}",
        json={"version": pending.json()["version"], "notes": "late"},
    )
    assert frozen.status_code == 403, frozen.text


async def test_tenant_isolation(members: dict[str, Any]) -> None:
    """A tenant without the workflow (or the document) sees 404."""
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        other = await _make_member(admin, "other", ["Tenant Admin"])
        await enable_modules(admin, other["tenant_id"])
        try:
            other_app = _app_for(other, ("Tenant Admin",))
            purchaser = _app_for(members["users"]["purchaser"], ("Purchase User",))
            doc = await _create_widget(purchaser)
            missing = await _transition(other_app, doc["id"], "Submit for Approval", 1)
            assert missing.status_code == 404, missing.text
        finally:
            await admin.execute("SET session_replication_role = 'replica'")
            try:
                for table in (
                    "t99.widget",
                    "core.naming_counter",
                    "audit.change_log",
                    "events.outbox",
                    "core.user_role",
                    "core.role",
                ):
                    await admin.execute(
                        f"DELETE FROM {table} WHERE tenant_id = $1", other["tenant_id"]
                    )
                await admin.execute('DELETE FROM core."user" WHERE id = $1', other["user_id"])
                await admin.execute("DELETE FROM core.tenant WHERE id = $1", other["tenant_id"])
                await delete_identity_user(admin, other["user_id"])
                await disable_modules(admin, other["tenant_id"])
            finally:
                await admin.execute("RESET session_replication_role")
    finally:
        await admin.close()


async def test_workflow_customization_endpoints(members: dict[str, Any]) -> None:
    """Tenant Admins preview/replace/reset; others get 403."""
    admin_app = _app_for(members["users"]["admin"], ("Tenant Admin",))
    visitor_app = _app_for(members["users"]["visitor"], ("Visitor",))
    refused = await _request(visitor_app, "GET", f"/api/v1/meta/{WIDGET}/workflow")
    assert refused.status_code == 403, refused.text
    current = await _request(admin_app, "GET", f"/api/v1/meta/{WIDGET}/workflow")
    assert current.status_code == 200, current.text
    assert current.json()["workflow"]["initial_state"] == "Draft"
    assert current.json()["customized"] is False
    preview_bad = await _request(
        admin_app,
        "POST",
        f"/api/v1/meta/{WIDGET}/customizations/preview",
        json={"kind": "workflow", "workflow": {"states": [], "transitions": []}},
    )
    assert preview_bad.status_code == 400, preview_bad.text
    ceiling_break = {
        "workflow": "Widget Approval",
        "states": WORKFLOW["states"],
        "transitions": [t for t in WORKFLOW["transitions"] if t["name"] != "Cancel"],
    }
    preview_ceiling = await _request(
        admin_app,
        "POST",
        f"/api/v1/meta/{WIDGET}/customizations/preview",
        json={"kind": "workflow", "workflow": ceiling_break},
    )
    assert preview_ceiling.status_code == 400, preview_ceiling.text
    replacement = {
        "workflow": "Widget Approval",
        "states": [
            *WORKFLOW["states"],
            {"name": "On Hold", "docstatus": 0, "edit_roles": []},
        ],
        "transitions": [
            *WORKFLOW["transitions"],
            {
                "name": "Hold",
                "from": "Pending Approval",
                "to": "On Hold",
                "roles": ["Purchase Manager", "Tenant Admin"],
            },
            {
                "name": "Resume",
                "from": "On Hold",
                "to": "Pending Approval",
                "roles": ["Purchase Manager", "Tenant Admin"],
            },
        ],
    }
    saved = await _request(admin_app, "PUT", f"/api/v1/meta/{WIDGET}/workflow", json=replacement)
    assert saved.status_code == 200, saved.text
    assert saved.json()["customized"] is True
    assert any(s["name"] == "On Hold" for s in saved.json()["workflow"]["states"])
    doc = await _create_widget(admin_app)
    assert doc["workflow_state"] == "Draft"
    reset = await _request(admin_app, "DELETE", f"/api/v1/meta/{WIDGET}/workflow")
    assert reset.status_code == 204, reset.text
    reread = await _request(admin_app, "GET", f"/api/v1/meta/{WIDGET}/workflow")
    assert reread.json()["customized"] is False
    forbidden_put = await _request(
        visitor_app, "PUT", f"/api/v1/meta/{WIDGET}/workflow", json=replacement
    )
    assert forbidden_put.status_code == 403, forbidden_put.text


async def test_workflow_ceiling_enforced_on_put(members: dict[str, Any]) -> None:
    """PUT rejects widened roles, replaced conditions, shortcuts and system events."""
    admin_app = _app_for(members["users"]["admin"], ("Tenant Admin",))

    def attempt(mutate: Any) -> Any:
        payload = json.loads(json.dumps(WORKFLOW))
        payload.pop("entity", None)
        mutate(payload)
        return payload

    widened = attempt(
        lambda payload: next(t for t in payload["transitions"] if t["name"] == "Approve").update(
            roles=["Purchase Manager", "Tenant Admin", "Director"]
        )
    )
    refused = await _request(admin_app, "PUT", f"/api/v1/meta/{WIDGET}/workflow", json=widened)
    assert refused.status_code == 400, refused.text
    assert "never widen" in refused.text

    replaced = attempt(
        lambda payload: next(t for t in payload["transitions"] if t["name"] == "Approve").update(
            condition="doc.status == 'Lead'"
        )
    )
    refused = await _request(admin_app, "PUT", f"/api/v1/meta/{WIDGET}/workflow", json=replaced)
    assert refused.status_code == 400, refused.text
    assert "may not replace the condition" in refused.text

    shortcut = attempt(
        lambda payload: payload["transitions"].append(
            {
                "name": "Fast track",
                "from": "Draft",
                "to": "Approved",
                "roles": ["Tenant Admin"],
            }
        )
    )
    refused = await _request(admin_app, "PUT", f"/api/v1/meta/{WIDGET}/workflow", json=shortcut)
    assert refused.status_code == 400, refused.text
    assert "between module states" in refused.text

    bypass = attempt(
        lambda payload: (
            payload["states"].append({"name": "On Hold", "docstatus": 0, "edit_roles": []}),
            payload["transitions"].append(
                {
                    "name": "Hold",
                    "from": "Pending Approval",
                    "to": "On Hold",
                    "roles": ["Tenant Admin"],
                }
            ),
            payload["transitions"].append(
                {
                    "name": "Sneak through",
                    "from": "On Hold",
                    "to": "Approved",
                    "roles": ["Tenant Admin"],
                }
            ),
        )
    )
    refused = await _request(admin_app, "PUT", f"/api/v1/meta/{WIDGET}/workflow", json=bypass)
    assert refused.status_code == 400, refused.text
    assert "exactly one module state" in refused.text

    forged = attempt(
        lambda payload: next(t for t in payload["transitions"] if t["name"] == "Approve").update(
            on_success="deleted"
        )
    )
    refused = await _request(admin_app, "PUT", f"/api/v1/meta/{WIDGET}/workflow", json=forged)
    assert refused.status_code == 400, refused.text
    assert "on_success" in refused.text

    tightened = attempt(
        lambda payload: next(t for t in payload["transitions"] if t["name"] == "Approve").update(
            condition="(doc.status == 'Active') and (doc.phone != '')"
        )
    )
    saved = await _request(admin_app, "PUT", f"/api/v1/meta/{WIDGET}/workflow", json=tightened)
    assert saved.status_code == 200, saved.text
    reset = await _request(admin_app, "DELETE", f"/api/v1/meta/{WIDGET}/workflow")
    assert reset.status_code == 204, reset.text


async def test_sla_breach_emits_once(members: dict[str, Any]) -> None:
    """Overdue documents emit workflow.sla_breached exactly once."""
    from erp_worker.workflow_sla import check_workflow_sla

    admin = await asyncpg.connect(ADMIN_DSN)
    engine = await asyncpg.connect(ADMIN_DSN)
    try:
        purchaser = _app_for(members["users"]["purchaser"], ("Purchase User",))
        async with record_published(ADMIN_DSN, OUTBOX_CHANNEL) as published:
            # The API's document event wakes the dispatcher after the commit
            # (issue #361: no outbox trigger).
            doc = await _create_widget(purchaser, phone="010-123")
            await published.wait_for(lambda message: message.channel == OUTBOX_CHANNEL)
        pending = await _transition(purchaser, doc["id"], "Submit for Approval", doc["version"])
        assert pending.status_code == 200, pending.text
        await engine.execute("SET session_replication_role = 'replica'")
        try:
            await engine.execute(
                "UPDATE t99.widget SET modified_at = now() - interval '6 hours' WHERE id = $1",
                UUID(doc["id"]),
            )
        finally:
            await engine.execute("RESET session_replication_role")
        tenant_id = members["tenant_id"]
        async with record_published(ADMIN_DSN, OUTBOX_CHANNEL) as published:
            first = await check_workflow_sla(engine, tenant_id=tenant_id)
            # The worker's SLA job wakes the dispatcher for its breach events.
            await published.wait_for(lambda message: message.channel == OUTBOX_CHANNEL)
        assert first["breached"] == 1, first
        events = await _outbox(admin, tenant_id, doc["id"])
        assert f"{WIDGET}.workflow.sla_breached" in events
        second = await check_workflow_sla(engine, tenant_id=tenant_id)
        assert second["breached"] == 0, second
    finally:
        await engine.close()
        await admin.close()
