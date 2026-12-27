"""Lifecycle API tests: submit/cancel/amend, immutability, delete (issue #23).

Runs against the shared local database with per-test tenants; everything
seeded is deleted afterwards. The scratch ``t99.Widget`` entity is flipped to
``is_submittable`` with an ``allow_on_submit`` phone field for the test
tenant fixture (reset in teardown), because the shipped metadata keeps
every entity draft-only in v0. Tenant Admin already holds the
submit/cancel rights on ``t99.Widget`` come from the scratch grants.
"""

from __future__ import annotations

import asyncio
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
from erp_api.resource import lifecycle
from erp_core.controllers import ControllerRegistry
from erp_core.data import Table, TenantConnection, update
from erp_core.db import close_pool
from erp_core.deps import RequestContext, get_request_context
from erp_core.errors import PermissionDenied
from erp_core.hooks import HookRegistry
from erp_core.kernel.catalog_hooks import reload_catalog_hooks
from erp_core.kernel.document_guards import DocumentRuleError
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.registries import EngineRegistries
from erp_core.testing import create_identity_user, delete_identity_user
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
COMPANY = "core.Company"
#: The scratch widget table as another data-layer writer sees it.
_WIDGET_TABLE = Table(
    "t99.widget", columns=("widget_name", "phone", "version", "modified_at"), register=False
)


async def _make_member(admin: asyncpg.Connection, tag: str, roles: list[str]) -> dict[str, Any]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    email = f"lc23api-{tag}-{user_id.hex}@test.example"
    slug = f"lc23-{tag}-{tenant_id.hex[:12]}"
    await create_identity_user(admin, user_id, email)
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Lifecycle {tag}",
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
    await create_identity_user(admin, user_id, f"lc23api-{tag}-{user_id.hex}@test.example")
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
    await ensure_widget(admin)
    tenant = await _make_member(admin, "shop", ["Tenant Admin"])
    tenant_id = tenant["tenant_id"]
    seller = await _add_user(admin, tenant_id, "seller", "Sales User")
    visitor = await _add_user(admin, tenant_id, "visitor", "Visitor")
    await enable_modules(admin, tenant_id)
    users = {
        "admin": {"tenant_id": tenant_id, "user_id": tenant["user_id"]},
        "seller": seller,
        "visitor": visitor,
    }
    # The scratch metadata keeps every entity draft-only; flip Widget to
    # submittable with an allow_on_submit phone field for these tests.
    await admin.execute("UPDATE meta.entity SET is_submittable = TRUE WHERE key = $1", WIDGET)
    await admin.execute(
        "UPDATE meta.field SET allow_on_submit = TRUE"
        " WHERE entity_key = $1 AND fieldname = 'phone'",
        WIDGET,
    )
    invalidate_all_cached()
    try:
        yield {"tenant_id": tenant_id, "users": users}
    finally:
        try:
            # The lifecycle trigger blocks hard deletes of submitted and
            # cancelled rows, so teardown bypasses triggers (superuser
            # connection, tenant-scoped deletes only).
            await admin.execute("SET session_replication_role = 'replica'")
            try:
                for table in (
                    "t99.widget",
                    "core.company",
                    "core.naming_counter",
                    "audit.change_log",
                    "events.outbox",
                    "core.user_role",
                    "core.role",
                ):
                    await admin.execute(f"DELETE FROM {table} WHERE tenant_id = $1", tenant_id)
                for uid in (tenant["user_id"], seller["user_id"], visitor["user_id"]):
                    await admin.execute('DELETE FROM core."user" WHERE id = $1', uid)
                await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
                for uid in (tenant["user_id"], seller["user_id"], visitor["user_id"]):
                    await delete_identity_user(admin, uid)
                await admin.execute(
                    "UPDATE meta.entity SET is_submittable = FALSE WHERE key = $1", WIDGET
                )
                await admin.execute(
                    "UPDATE meta.field SET allow_on_submit = FALSE"
                    " WHERE entity_key = $1 AND fieldname = 'phone'",
                    WIDGET,
                )
                await disable_modules(admin, tenant_id)
            finally:
                await admin.execute("RESET session_replication_role")
        finally:
            await drop_widget(admin)
            invalidate_all_cached()
            await admin.close()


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


async def _create_widget(app: FastAPI, name: str = "Acme BV") -> Any:
    created = await _request(app, "POST", f"/api/v1/resource/{WIDGET}", json={"widget_name": name})
    assert created.status_code == 201, created.text
    data: Any = created.json()
    return data


async def test_submit_cancel_amend_happy_path(members: dict[str, Any]) -> None:
    """Draft -> submit -> cancel -> amend, with NAME-1 linked to the original."""
    app = _app_for(members["users"]["admin"], ("Tenant Admin",))
    doc = await _create_widget(app)
    assert doc["docstatus"] == 0

    submitted = await _request(
        app,
        "POST",
        f"/api/v1/resource/{WIDGET}/{doc['id']}/actions/submit",
        json={"version": doc["version"]},
    )
    assert submitted.status_code == 200, submitted.text
    assert submitted.json()["docstatus"] == 1
    assert submitted.json()["version"] == doc["version"] + 1

    # allow_on_submit fields stay writable while submitted ...
    editable = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/{WIDGET}/{doc['id']}",
        json={"phone": "+31-20-1234567", "version": submitted.json()["version"]},
    )
    assert editable.status_code == 200, editable.text
    assert editable.json()["phone"] == "+31-20-1234567"

    # ... everything else is a 400 on the owner's own document.
    frozen = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/{WIDGET}/{doc['id']}",
        json={"widget_name": "Renamed", "version": editable.json()["version"]},
    )
    assert frozen.status_code == 400

    cancelled = await _request(
        app,
        "POST",
        f"/api/v1/resource/{WIDGET}/{doc['id']}/actions/cancel",
        json={"version": editable.json()["version"]},
    )
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["docstatus"] == 2

    # Cancelled documents are fully read-only through the API too.
    read_only = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/{WIDGET}/{doc['id']}",
        json={"phone": "+31-20-0000000", "version": cancelled.json()["version"]},
    )
    assert read_only.status_code == 400

    amended = await _request(
        app,
        "POST",
        f"/api/v1/resource/{WIDGET}/{doc['id']}/actions/amend",
        json={"version": cancelled.json()["version"]},
    )
    assert amended.status_code == 200, amended.text
    amended_doc = amended.json()
    assert amended_doc["docstatus"] == 0
    assert amended_doc["name"] == f"{doc['name']}-1"
    assert amended_doc["widget_name"] == "Acme BV"

    reread = await _request(app, "GET", f"/api/v1/resource/{WIDGET}/{doc['id']}")
    assert reread.status_code == 200
    assert reread.json()["docstatus"] == 2


async def test_submit_cancel_need_the_matching_right(members: dict[str, Any]) -> None:
    """Sales User holds no submit/cancel grant: 403 names entity and right."""
    admin_app = _app_for(members["users"]["admin"], ("Tenant Admin",))
    seller_app = _app_for(members["users"]["seller"], ("Sales User",))
    visitor_app = _app_for(members["users"]["visitor"], ("Visitor",))
    doc = await _create_widget(admin_app)

    refused = await _request(
        seller_app,
        "POST",
        f"/api/v1/resource/{WIDGET}/{doc['id']}/actions/submit",
        json={"version": doc["version"]},
    )
    assert refused.status_code == 403
    assert WIDGET in refused.json()["detail"]
    assert "submit" in refused.json()["detail"]

    stranger = await _request(
        visitor_app,
        "POST",
        f"/api/v1/resource/{WIDGET}/{doc['id']}/actions/submit",
        json={"version": doc["version"]},
    )
    assert stranger.status_code == 403

    # The refused transition changed nothing.
    reread = await _request(admin_app, "GET", f"/api/v1/resource/{WIDGET}/{doc['id']}")
    assert reread.json()["docstatus"] == 0


async def test_lifecycle_state_guards(members: dict[str, Any]) -> None:
    """Wrong-state transitions are 400; bad versions are 400/409; unknown is 404."""
    app = _app_for(members["users"]["admin"], ("Tenant Admin",))
    doc = await _create_widget(app)
    base = f"/api/v1/resource/{WIDGET}/{doc['id']}/actions"

    assert (
        await _request(app, "POST", f"{base}/cancel", json={"version": doc["version"]})
    ).status_code == 400
    assert (
        await _request(app, "POST", f"{base}/amend", json={"version": doc["version"]})
    ).status_code == 400
    assert (await _request(app, "POST", f"{base}/submit", json={})).status_code == 400
    assert (
        await _request(app, "POST", f"{base}/submit", json={"version": doc["version"] + 9})
    ).status_code == 409

    submitted = (
        await _request(app, "POST", f"{base}/submit", json={"version": doc["version"]})
    ).json()
    assert (
        await _request(app, "POST", f"{base}/submit", json={"version": submitted["version"]})
    ).status_code == 400
    assert (
        await _request(app, "POST", f"{base}/amend", json={"version": submitted["version"]})
    ).status_code == 400

    assert (await _request(app, "POST", f"{base}/ship", json={"version": 1})).status_code == 404
    assert (
        await _request(app, "POST", "/api/v1/resource/nope.Nope/x/actions/submit", json={})
    ).status_code == 404


async def _act(app: FastAPI, doc_id: str, action: str, version: int) -> httpx.Response:
    """One lifecycle action, ``delete`` included, at ``version``."""
    url = f"/api/v1/resource/{WIDGET}/{doc_id}"
    if action == "delete":
        return await _request(app, "DELETE", url, json={"version": version})
    return await _request(app, "POST", f"{url}/actions/{action}", json={"version": version})


async def test_outdated_version_conflicts_before_the_docstatus(members: dict[str, Any]) -> None:
    """The loser of a race hears 409, not that its action is invalid (#404).

    Each action the docstatus rules out is sent with a version the document
    has left (409), then with the current one (400). Without the action's
    right, both are 403.
    """
    app = _app_for(members["users"]["admin"], ("Tenant Admin",))
    seller = _app_for(members["users"]["seller"], ("Sales User",))
    visitor = _app_for(members["users"]["visitor"], ("Visitor",))
    doc = await _create_widget(app)
    patched = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/{WIDGET}/{doc['id']}",
        json={"version": doc["version"], "phone": "+31-20-1234567"},
    )
    assert patched.status_code == 200, patched.text
    version = patched.json()["version"]

    for move, ruled_out in (
        (None, ("cancel", "amend")),
        ("submit", ("submit", "amend", "delete")),
        ("cancel", ("submit", "cancel")),
    ):
        if move is not None:
            moved = await _act(app, doc["id"], move, version)
            assert moved.status_code == 200, moved.text
            version = moved.json()["version"]
        for action in ruled_out:
            late = await _act(app, doc["id"], action, version - 1)
            assert late.status_code == 409, (action, late.text)
            assert late.json()["details"]["current_version"] == version, action
            invalid = await _act(app, doc["id"], action, version)
            assert invalid.status_code == 400, (action, invalid.text)
            # Sales User reads the widget and may amend, nothing else here.
            outsiders = (visitor,) if action == "amend" else (visitor, seller)
            for outsider in outsiders:
                for sent in (version - 1, version):
                    refused = await _act(outsider, doc["id"], action, sent)
                    assert refused.status_code == 403, (action, refused.text)


async def test_delete_rules(members: dict[str, Any]) -> None:
    """Drafts delete outright; submitted need cancel first; cancelled soft-delete."""
    app = _app_for(members["users"]["admin"], ("Tenant Admin",))

    draft = await _create_widget(app, "Draft BV")
    gone = await _request(
        app,
        "DELETE",
        f"/api/v1/resource/{WIDGET}/{draft['id']}",
        json={"version": draft["version"]},
    )
    assert gone.status_code == 204, gone.text
    assert (
        await _request(app, "GET", f"/api/v1/resource/{WIDGET}/{draft['id']}")
    ).status_code == 404

    doc = await _create_widget(app, "Keep BV")
    submitted = (
        await _request(
            app,
            "POST",
            f"/api/v1/resource/{WIDGET}/{doc['id']}/actions/submit",
            json={"version": doc["version"]},
        )
    ).json()
    blocked = await _request(
        app,
        "DELETE",
        f"/api/v1/resource/{WIDGET}/{doc['id']}",
        json={"version": submitted["version"]},
    )
    assert blocked.status_code == 400

    cancelled = (
        await _request(
            app,
            "POST",
            f"/api/v1/resource/{WIDGET}/{doc['id']}/actions/cancel",
            json={"version": submitted["version"]},
        )
    ).json()
    assert cancelled["docstatus"] == 2
    soft = await _request(
        app,
        "DELETE",
        f"/api/v1/resource/{WIDGET}/{doc['id']}",
        json={"version": cancelled["version"]},
    )
    assert soft.status_code == 200, soft.text
    assert soft.json()["deleted_at"] is not None
    assert (await _request(app, "GET", f"/api/v1/resource/{WIDGET}/{doc['id']}")).status_code == 404


async def test_deletion_hooks_run_for_drafts_and_cancelled_documents(
    members: dict[str, Any],
) -> None:
    """A module can refuse a deletion, or act on it, whatever state the document is in."""
    ran: list[tuple[str, str, bool]] = []
    refusing = True

    def note(event: str) -> Any:
        async def hook(doc: dict[str, Any], ctx: Any) -> None:
            ran.append((event, doc["widget_name"], ctx.document_id == UUID(str(doc["id"]))))
            if refusing:
                raise PermissionDenied("Kept.")

        return hook

    hooks = HookRegistry()
    hooks.register(WIDGET, "before_delete", note("before"))
    hooks.register(WIDGET, "after_delete", note("after"))
    hooks.freeze(module_order=["core"])
    app = _app_for(members["users"]["admin"], ("Tenant Admin",))
    controllers = ControllerRegistry()
    controllers.freeze(module_order=["core"])
    app.state.engine_registries = EngineRegistries(
        controllers=controllers, hooks=hooks, order=("core",), dependencies={"core": ()}
    )

    draft = await _create_widget(app, "Draft BV")
    cancelled = await _create_widget(app, "Cancelled BV")
    for action in ("submit", "cancel"):
        moved = await _act(app, cancelled["id"], action, cancelled["version"])
        assert moved.status_code == 200, moved.text
        cancelled = moved.json()
    for document, status in ((draft, 204), (cancelled, 200)):
        path = f"/api/v1/resource/{WIDGET}/{document['id']}"
        version = {"version": document["version"]}
        name = document["widget_name"]
        ran.clear()
        refusing = True
        refused = await _request(app, "DELETE", path, json=version)
        assert refused.status_code == 403, refused.text
        assert (await _request(app, "GET", path)).status_code == 200
        refusing = False
        deleted = await _request(app, "DELETE", path, json=version)
        assert deleted.status_code == status, deleted.text
        assert ran == [("before", name, True), ("before", name, True), ("after", name, True)]


async def test_data_layer_rejects_writes_to_submitted_documents(members: dict[str, Any]) -> None:
    """The immutability backstop fires below the API: data-layer UPDATEs fail."""
    admin = await _admin_conn()
    try:
        app = _app_for(members["users"]["admin"], ("Tenant Admin",))
        doc = await _create_widget(app, "DB BV")
        submitted = (
            await _request(
                app,
                "POST",
                f"/api/v1/resource/{WIDGET}/{doc['id']}/actions/submit",
                json={"version": doc["version"]},
            )
        ).json()
        assert submitted["docstatus"] == 1
        await reload_catalog_hooks(admin)
        with pytest.raises(DocumentRuleError) as exc:
            await update(
                TenantConnection(admin, members["tenant_id"]),
                _WIDGET_TABLE,
                UUID(doc["id"]),
                {"widget_name": "Bypass"},
            )
        assert (
            exc.value.reason == "Cannot change t99.widget document: it is submitted and immutable"
        )
    finally:
        await admin.close()


async def test_non_submittable_entity_rejects_submit(members: dict[str, Any]) -> None:
    """core.Company stays draft-only in v0: submit is a 400, not a 403/404."""
    app = _app_for(members["users"]["admin"], ("Tenant Admin",))
    created = await _request(
        app, "POST", f"/api/v1/resource/{COMPANY}", json={"company_name": "Draft Co"}
    )
    assert created.status_code == 201, created.text
    doc = created.json()
    refused = await _request(
        app,
        "POST",
        f"/api/v1/resource/{COMPANY}/{doc['id']}/actions/submit",
        json={"version": doc["version"]},
    )
    assert refused.status_code == 400


async def test_stale_submit_after_concurrent_commit(
    members: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A writer committing between load and lock still loses with a 409 (issue #274).

    Moved here from the inventory suite (issue #347): it patches the
    engine's ``_load_for_action``, an internal module tests never import.
    """
    app = _app_for(members["users"]["admin"], ("Tenant Admin",))
    doc = await _create_widget(app, "Race BV")
    version = doc["version"]
    original = lifecycle._load_for_action

    async def racing(*args: Any, **kwargs: Any) -> Any:
        result = await original(*args, **kwargs)
        conn = await _admin_conn()
        try:
            # Another writer through the data layer: the kernel bumps the version.
            await update(
                TenantConnection(conn, members["tenant_id"]),
                _WIDGET_TABLE,
                UUID(doc["id"]),
                {"phone": "+31-20-7654321"},
            )
        finally:
            await conn.close()
        return result

    monkeypatch.setattr(lifecycle, "_load_for_action", racing)
    response = await _request(
        app,
        "POST",
        f"/api/v1/resource/{WIDGET}/{doc['id']}/actions/submit",
        json={"version": version},
    )
    assert response.status_code == 409, response.text
    assert response.json()["details"]["current_version"] == version + 1
    monkeypatch.undo()
    reread = await _request(app, "GET", f"/api/v1/resource/{WIDGET}/{doc['id']}")
    assert reread.json()["docstatus"] == 0, reread.text
    assert reread.json()["phone"] == "+31-20-7654321", reread.text
    assert reread.json()["version"] == version + 1, reread.text


async def test_meta_reports_caller_rights_per_role(members: dict[str, Any]) -> None:
    """Entity meta carries the caller's lifecycle rights (issue #272).

    Tenant Admin holds every right on the scratch Widget; Sales User may
    create and write but holds no delete/submit/cancel grant; a temporary
    submit grant makes them a submit-but-not-cancel role. Rights mirror
    the owner-blind gate the lifecycle routes enforce, and the ETag still
    varies with roles so a role change never serves a stale verdict.
    """
    admin_app = _app_for(members["users"]["admin"], ("Tenant Admin",))
    seller_app = _app_for(members["users"]["seller"], ("Sales User",))

    admin_meta = await _request(admin_app, "GET", f"/api/v1/meta/{WIDGET}")
    assert admin_meta.status_code == 200, admin_meta.text
    assert admin_meta.json()["caller_rights"] == {
        "create": True,
        "write": True,
        "delete": True,
        "submit": True,
        "cancel": True,
        "export": True,
        "import": True,
    }

    seller_meta = await _request(seller_app, "GET", f"/api/v1/meta/{WIDGET}")
    assert seller_meta.status_code == 200, seller_meta.text
    assert seller_meta.json()["caller_rights"] == {
        "create": True,
        "write": True,
        "delete": False,
        "submit": False,
        "cancel": False,
        "export": False,
        "import": True,
    }

    admin_etag = admin_meta.headers["etag"]
    seller_etag = seller_meta.headers["etag"]
    assert admin_etag != seller_etag

    # A stale role's ETag never validates another role's response.
    cross = await _request(
        seller_app, "GET", f"/api/v1/meta/{WIDGET}", headers={"if-none-match": admin_etag}
    )
    assert cross.status_code == 200, cross.text

    admin = await _admin_conn()
    try:
        await admin.execute(
            "UPDATE meta.permission SET can_submit = TRUE WHERE entity_key = $1 AND role = $2",
            WIDGET,
            "Sales User",
        )
        try:
            granted = await _request(seller_app, "GET", f"/api/v1/meta/{WIDGET}")
            assert granted.status_code == 200, granted.text
            assert granted.json()["caller_rights"]["submit"] is True
            assert granted.json()["caller_rights"]["cancel"] is False
            # Creating without a field to fill is no import (issue #512).
            await admin.execute(
                "UPDATE meta.permission SET can_write = FALSE"
                " WHERE entity_key = $1 AND role = 'Sales User'",
                WIDGET,
            )
            fixed = (await _request(seller_app, "GET", f"/api/v1/meta/{WIDGET}")).json()
            assert fixed["caller_rights"]["create"] is True
            assert fixed["caller_rights"]["import"] is False
        finally:
            await admin.execute(
                "UPDATE meta.permission SET can_write = TRUE, can_submit = FALSE"
                " WHERE entity_key = $1 AND role = $2",
                WIDGET,
                "Sales User",
            )
    finally:
        await admin.close()


@pytest.mark.parametrize("action", ["submit", "cancel"])
async def test_an_action_does_not_wait_for_a_foreign_key_check(
    members: dict[str, Any], action: str
) -> None:
    """Deleting a record the document links to must not deadlock with its submit.

    That delete checks the linking rows with ``KEY SHARE`` and holds the
    record, which the submit's own postings may need. So the action locks
    the document without waiting for the check.
    """
    app = _app_for(members["users"]["admin"], ("Tenant Admin",))
    doc = await _create_widget(app)
    if action == "cancel":
        doc = (await _act(app, doc["id"], "submit", doc["version"])).json()
    other = await asyncpg.connect(ADMIN_DSN)
    try:
        async with other.transaction():
            await other.fetch("SELECT 1 FROM t99.widget WHERE id = $1 FOR KEY SHARE", doc["id"])
            moved = await asyncio.wait_for(_act(app, doc["id"], action, doc["version"]), 5)
        assert moved.status_code == 200, moved.text
    finally:
        await other.close()
