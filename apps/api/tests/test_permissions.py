"""Permission enforcement tests for the resource and metadata APIs (issue #26).

Runs against the shared local database with per-test tenants; everything
seeded is deleted afterwards. Covers the four-layer model end to end:
role-right grants (allowed and denied with 403 per exercised right),
permlevel field filtering on read and write, record rules hiding rows
(404 on read, excluded from lists), tenant ``permission_rule``
customizations tightening a module grant, and sync loading of the module
``permissions.yaml`` defaults.
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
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
from erp_core.metadata.sync import sync_module_metadata
from fastapi import FastAPI

ADMIN_DSN = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
)
REPO_ROOT = Path(__file__).resolve().parents[3]

pytestmark = pytest.mark.db

CUSTOMER = "crm.Customer"
COMPANY = "core.Company"


async def _make_member(admin: asyncpg.Connection, tag: str, roles: list[str]) -> dict[str, Any]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    email = f"res26api-{tag}-{user_id.hex}@test.example"
    slug = f"r26api-{tag}-{tenant_id.hex[:12]}"
    await admin.execute(
        "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
        user_id,
        email,
    )
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Res26 API {tag}",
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
    await admin.execute(
        "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
        user_id,
        f"res26api-{tag}-{user_id.hex}@test.example",
    )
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
    tenant = await _make_member(admin, "shop", ["Tenant Admin"])
    tenant_id = tenant["tenant_id"]
    seller = await _add_user(admin, tenant_id, "seller", "Sales User")
    visitor = await _add_user(admin, tenant_id, "visitor", "Visitor")
    users = {
        "admin": {"tenant_id": tenant_id, "user_id": tenant["user_id"]},
        "seller": seller,
        "visitor": visitor,
    }
    seller_user = seller["user_id"]
    visitor_user = visitor["user_id"]
    try:
        yield {"tenant_id": tenant_id, "users": users}
    finally:
        try:
            await admin.execute("DELETE FROM meta.record_rule WHERE module = '__test__'")
            await admin.execute(
                "DELETE FROM meta.customization WHERE target IN ($1, $2)",
                COMPANY,
                CUSTOMER,
            )
            await admin.execute(
                "UPDATE meta.field SET permlevel = 0 WHERE entity_key = $1 AND fieldname = 'notes'",
                CUSTOMER,
            )
            for table in (
                "crm.customer",
                "core.company",
                "core.naming_counter",
                # change_log last: the audit triggers on role/user_role
                # fire during teardown, so their rows are cleaned up too.
                "events.outbox",
                "core.user_role",
                "core.role",
                "audit.change_log",
            ):
                await admin.execute(f"DELETE FROM {table} WHERE tenant_id = $1", tenant_id)
            for uid in (tenant["user_id"], seller_user, visitor_user):
                await admin.execute('DELETE FROM core."user" WHERE id = $1', uid)
            await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
            for uid in (tenant["user_id"], seller_user, visitor_user):
                await admin.execute("DELETE FROM auth.users WHERE id = $1", uid)
        finally:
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


async def test_sales_user_allowed_rights(members: dict[str, Any]) -> None:
    admin_app = _app_for(members["users"]["admin"], ("Tenant Admin",))
    seller_app = _app_for(members["users"]["seller"], ("Sales User",))

    created = await _request(
        seller_app,
        "POST",
        f"/api/v1/resource/{CUSTOMER}",
        json={"customer_name": "Acme BV"},
    )
    assert created.status_code == 201, created.text
    doc_id = created.json()["id"]

    assert (await _request(seller_app, "GET", f"/api/v1/resource/{CUSTOMER}")).status_code == 200
    read = await _request(seller_app, "GET", f"/api/v1/resource/{CUSTOMER}/{doc_id}")
    assert read.status_code == 200
    patched = await _request(
        seller_app,
        "PATCH",
        f"/api/v1/resource/{CUSTOMER}/{doc_id}",
        json={"phone": "+31-20-1234567", "version": created.json()["version"]},
    )
    assert patched.status_code == 200, patched.text

    # The module grants no delete/export/print to Sales User: no endpoint
    # exists for those rights, so there is nothing to bypass; the union
    # logic itself is covered by the pure unit tests.
    assert (await _request(admin_app, "GET", f"/api/v1/resource/{CUSTOMER}")).status_code == 200


async def test_ungranted_role_is_denied_everywhere(members: dict[str, Any]) -> None:
    admin_app = _app_for(members["users"]["admin"], ("Tenant Admin",))
    created = await _request(
        admin_app,
        "POST",
        f"/api/v1/resource/{CUSTOMER}",
        json={"customer_name": "Hidden BV"},
    )
    assert created.status_code == 201, created.text
    doc_id = created.json()["id"]

    visitor_app = _app_for(members["users"]["visitor"], ("Visitor",))
    listed = await _request(visitor_app, "GET", f"/api/v1/resource/{CUSTOMER}")
    assert listed.status_code == 403
    assert listed.json()["type"] == "forbidden"
    assert CUSTOMER in listed.json()["title"] and "read" in listed.json()["title"]
    denied = await _request(visitor_app, "GET", f"/api/v1/resource/{CUSTOMER}/{doc_id}")
    assert denied.status_code == 403
    refused = await _request(
        visitor_app,
        "POST",
        f"/api/v1/resource/{CUSTOMER}",
        json={"customer_name": "Nope"},
    )
    assert refused.status_code == 403
    assert CUSTOMER in refused.json()["title"] and "create" in refused.json()["title"]


async def test_record_rule_hides_rows_from_list_and_read(members: dict[str, Any]) -> None:
    admin = await _admin_conn()
    try:
        await admin.execute(
            "INSERT INTO meta.record_rule"
            " (entity_key, module, roles, apply_to, filter, is_active)"
            " VALUES ($1, '__test__', $2, $3, $4::jsonb, TRUE)",
            CUSTOMER,
            ["Sales User"],
            ["read", "write"],
            json.dumps({"field": "owner_id", "op": "=", "value": "$user.id"}),
        )
        invalidate_all_cached()
        admin_app = _app_for(members["users"]["admin"], ("Tenant Admin",))
        seller_app = _app_for(members["users"]["seller"], ("Sales User",))

        admin_doc = await _request(
            admin_app,
            "POST",
            f"/api/v1/resource/{CUSTOMER}",
            json={"customer_name": "Admin owned"},
        )
        assert admin_doc.status_code == 201, admin_doc.text
        seller_doc = await _request(
            seller_app,
            "POST",
            f"/api/v1/resource/{CUSTOMER}",
            json={"customer_name": "Seller owned"},
        )
        assert seller_doc.status_code == 201, seller_doc.text

        items = (await _request(seller_app, "GET", f"/api/v1/resource/{CUSTOMER}")).json()["items"]
        names = {item["customer_name"] for item in items}
        assert names == {"Seller owned"}

        hidden = await _request(
            seller_app, "GET", f"/api/v1/resource/{CUSTOMER}/{admin_doc.json()['id']}"
        )
        assert hidden.status_code == 404

        # A role outside the rule still sees everything: existence of the
        # rule does not leak through a 403 either.
        admin_items = (await _request(admin_app, "GET", f"/api/v1/resource/{CUSTOMER}")).json()[
            "items"
        ]
        assert {item["customer_name"] for item in admin_items} >= {
            "Admin owned",
            "Seller owned",
        }
    finally:
        await admin.execute("DELETE FROM meta.record_rule WHERE module = '__test__'")
        invalidate_all_cached()
        await admin.close()


async def test_tenant_permission_rule_tightens_module_grant(
    members: dict[str, Any],
) -> None:
    admin = await _admin_conn()
    try:
        seller_app = _app_for(members["users"]["seller"], ("Sales User",))
        created = await _request(
            seller_app,
            "POST",
            f"/api/v1/resource/{CUSTOMER}",
            json={"customer_name": "Tighten BV"},
        )
        assert created.status_code == 201, created.text
        doc_id = created.json()["id"]

        payload = {
            "entity": CUSTOMER,
            "role": "Sales User",
            "permlevel": 0,
            "read": True,
            "write": False,
            "create": True,
            "delete": False,
            "submit": False,
            "cancel": False,
            "export": False,
            "print": False,
        }
        await admin.execute(
            "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
            " VALUES ($1, $2, 'permission_rule', $3::jsonb)",
            members["tenant_id"],
            CUSTOMER,
            json.dumps(payload),
        )
        invalidate_all_cached()

        assert (
            await _request(seller_app, "GET", f"/api/v1/resource/{CUSTOMER}/{doc_id}")
        ).status_code == 200
        current = await _request(seller_app, "GET", f"/api/v1/resource/{CUSTOMER}/{doc_id}")
        tightened = await _request(
            seller_app,
            "PATCH",
            f"/api/v1/resource/{CUSTOMER}/{doc_id}",
            json={"phone": "+31-20-9999999", "version": current.json()["version"]},
        )
        assert tightened.status_code == 403
        assert CUSTOMER in tightened.json()["title"]
    finally:
        await admin.execute(
            "DELETE FROM meta.customization WHERE target = $1 AND kind = 'permission_rule'",
            CUSTOMER,
        )
        invalidate_all_cached()
        await admin.close()


async def test_permlevel_fields_filtered_on_read_and_rejected_on_write(
    members: dict[str, Any],
) -> None:
    admin = await _admin_conn()
    try:
        await admin.execute(
            "UPDATE meta.field SET permlevel = 1 WHERE entity_key = $1 AND fieldname = 'notes'",
            CUSTOMER,
        )
        invalidate_all_cached()
        admin_app = _app_for(members["users"]["admin"], ("Tenant Admin",))

        created = await _request(
            admin_app,
            "POST",
            f"/api/v1/resource/{CUSTOMER}",
            json={"customer_name": "Level BV", "notes": "secret"},
        )
        # The module grants no level-1 right, so the write is refused even
        # for Tenant Admin: default deny applies per permlevel too.
        assert created.status_code == 400, created.text

        created = await _request(
            admin_app,
            "POST",
            f"/api/v1/resource/{CUSTOMER}",
            json={"customer_name": "Level BV"},
        )
        assert created.status_code == 201, created.text
        assert "notes" not in created.json()
        read = await _request(
            admin_app, "GET", f"/api/v1/resource/{CUSTOMER}/{created.json()['id']}"
        )
        assert read.status_code == 200
        assert "notes" not in read.json()
        items = (await _request(admin_app, "GET", f"/api/v1/resource/{CUSTOMER}")).json()["items"]
        assert all("notes" not in item for item in items)

        refused = await _request(
            admin_app,
            "PATCH",
            f"/api/v1/resource/{CUSTOMER}/{created.json()['id']}",
            json={"notes": "later", "version": created.json()["version"]},
        )
        assert refused.status_code == 400
    finally:
        await admin.execute(
            "UPDATE meta.field SET permlevel = 0 WHERE entity_key = $1 AND fieldname = 'notes'",
            CUSTOMER,
        )
        invalidate_all_cached()
        await admin.close()


async def test_meta_endpoint_requires_read_grant(members: dict[str, Any]) -> None:
    visitor_app = _app_for(members["users"]["visitor"], ("Visitor",))
    denied = await _request(visitor_app, "GET", f"/api/v1/meta/{CUSTOMER}")
    assert denied.status_code == 403
    assert denied.json()["type"] == "forbidden"

    seller_app = _app_for(members["users"]["seller"], ("Sales User",))
    allowed = await _request(seller_app, "GET", f"/api/v1/meta/{CUSTOMER}")
    assert allowed.status_code == 200


async def test_sync_loads_module_permission_defaults() -> None:
    admin = await _admin_conn()
    try:
        result = await sync_module_metadata("crm", conn=admin, repo_root=REPO_ROOT)
        assert result.changed is False
        rows = await admin.fetch(
            "SELECT role, permlevel, can_read, can_write, can_create,"
            " can_delete, can_export, can_print"
            " FROM meta.permission WHERE entity_key = $1 AND is_active",
            CUSTOMER,
        )
        by_role = {row["role"]: dict(row) for row in rows}
        assert set(by_role) >= {"Tenant Admin", "Sales User", "Sales Manager"}
        assert by_role["Tenant Admin"]["permlevel"] == 0
        assert all(
            by_role["Tenant Admin"][column]
            for column in (
                "can_read",
                "can_write",
                "can_create",
                "can_delete",
                "can_export",
                "can_print",
            )
        )
        assert by_role["Sales User"]["can_read"] is True
        assert by_role["Sales User"]["can_write"] is True
        assert by_role["Sales User"]["can_create"] is True
        assert by_role["Sales User"]["can_delete"] is False
        assert by_role["Sales Manager"]["can_delete"] is True
        assert by_role["Sales Manager"]["can_export"] is True
        assert by_role["Sales Manager"]["can_print"] is True
    finally:
        await admin.close()
