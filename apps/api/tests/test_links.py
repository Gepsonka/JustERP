"""Link, dynamic_link, search and dot-path join tests (issue #25).

Backend only: ``apps/api/src/erp_api/resource.py`` (link validation, the
``GET /resource/{entity}/search`` endpoint, dot-path joins), the
``table_alias`` support in ``packages/erp-core/src/erp_core/filters.py``
and the ``dynamic_link`` UUID coercion in ``apps/api/src/erp_api/models.py``
(``ARCHITECTURE.md`` §7.2, §11 step 9, §12).

Everything runs against the shared local database with per-test tenants
(one "shop" tenant with an admin and a seller, plus a second tenant for
the cross-tenant cases); everything seeded is deleted afterwards. Link
fields do not exist in the shipped modules yet, so the suite adds them
as tenant ``custom_field`` customizations (storage ``custom``, no
migration) and removes them in cleanup.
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
from erp_core.db import close_pool
from erp_core.deps import RequestContext, get_request_context
from erp_core.metadata.compiler import invalidate_all_cached
from fastapi import FastAPI
from scratch import (
    delete_widget_rows,
    disable_modules,
    drop_widget,
    enable_modules,
    ensure_widget,
)

ADMIN_DSN = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
)

pytestmark = pytest.mark.db

COMPANY = "core.Company"
WIDGET = "t99.Widget"

#: Link under test: Widget.primary_company -> core.Company (custom link).
WIDGET_LINK = {
    "name": "primary_company",
    "type": "link",
    "label": "Primary Company",
    "target": COMPANY,
}

#: Second hop for the two-level tests: Company.hq_contact -> t99.Widget.
COMPANY_LINK = {
    "name": "hq_contact",
    "type": "link",
    "label": "HQ Contact",
    "target": WIDGET,
}

#: Dynamic link under test: Widget.party + Widget.party_type.
PARTY_TYPE_FIELD = {
    "name": "party_type",
    "type": "data",
    "label": "Party Type",
}
PARTY_FIELD = {
    "name": "party",
    "type": "dynamic_link",
    "label": "Party",
    "options": {"entity_field": "party_type"},
}


async def _make_member(admin: asyncpg.Connection, tag: str, roles: list[str]) -> dict[str, Any]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
        user_id,
        f"link25-{tag}-{user_id.hex}@test.example",
    )
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Link25 {tag}",
        f"link25-{tag}-{tenant_id.hex[:12]}",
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
        f"link25-{tag}-{user_id.hex}@test.example",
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
async def shop() -> AsyncIterator[dict[str, Any]]:
    """Tenant A (admin + seller) and tenant B (admin); cleaned up after."""
    admin = await asyncpg.connect(ADMIN_DSN)
    await ensure_widget(admin)
    tenant_a = await _make_member(admin, "a", ["Tenant Admin"])
    seller_a = await _add_user(admin, tenant_a["tenant_id"], "seller", "Sales User")
    tenant_b = await _make_member(admin, "b", ["Tenant Admin"])
    await enable_modules(admin, tenant_a["tenant_id"])
    await enable_modules(admin, tenant_b["tenant_id"])
    state = {"tenant_a": tenant_a, "seller_a": seller_a, "tenant_b": tenant_b}
    try:
        yield state
    finally:
        try:
            await admin.execute("DELETE FROM meta.record_rule WHERE module = '__test__'")
            for tenant in (tenant_a, tenant_b):
                for target in (COMPANY, WIDGET):
                    await admin.execute(
                        "DELETE FROM meta.customization WHERE target = $1 AND tenant_id = $2",
                        target,
                        tenant["tenant_id"],
                    )
            for tenant in (tenant_a, tenant_b):
                await admin.execute(
                    "DELETE FROM core.company WHERE tenant_id = $1", tenant["tenant_id"]
                )
                await delete_widget_rows(admin, tenant["tenant_id"])
                await admin.execute(
                    "DELETE FROM core.naming_counter WHERE tenant_id = $1",
                    tenant["tenant_id"],
                )
                await admin.execute(
                    "DELETE FROM events.outbox WHERE tenant_id = $1", tenant["tenant_id"]
                )
                await admin.execute(
                    "DELETE FROM core.user_role WHERE tenant_id = $1", tenant["tenant_id"]
                )
                await admin.execute(
                    "DELETE FROM core.role WHERE tenant_id = $1", tenant["tenant_id"]
                )
                # Last: the audit triggers on role/user_role fire during
                # teardown, so their rows are cleaned up here too.
                await admin.execute(
                    "DELETE FROM audit.change_log WHERE tenant_id = $1", tenant["tenant_id"]
                )
            for user_id in (
                tenant_a["user_id"],
                seller_a["user_id"],
                tenant_b["user_id"],
            ):
                await admin.execute('DELETE FROM core."user" WHERE id = $1', user_id)
            for tenant in (tenant_a, tenant_b):
                await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant["tenant_id"])
            for user_id in (
                tenant_a["user_id"],
                seller_a["user_id"],
                tenant_b["user_id"],
            ):
                await admin.execute("DELETE FROM auth.users WHERE id = $1", user_id)
            for tenant in (tenant_a, tenant_b):
                await disable_modules(admin, tenant["tenant_id"])
        finally:
            await drop_widget(admin)
            invalidate_all_cached()
            await admin.close()


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
    yield
    await close_pool()


def _ctx_for(member: dict[str, Any]) -> RequestContext:
    return RequestContext(
        user_id=str(member["user_id"]),
        tenant_id=str(member["tenant_id"]),
        roles=tuple(member.get("roles", ("Tenant Admin",))),
        platform_admin=False,
        principal_type="user",
        scopes=(),
    )


def _app_for(member: dict[str, Any]) -> FastAPI:
    app = create_app()

    def _override() -> RequestContext:
        return _ctx_for(member)

    app.dependency_overrides[get_request_context] = _override
    return app


async def _request(app: FastAPI, method: str, path: str, **kwargs: Any) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.request(method, path, **kwargs)


async def _add_custom_field(
    admin: asyncpg.Connection, tenant_id: UUID, entity: str, payload: dict[str, Any]
) -> None:
    await admin.execute(
        "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
        " VALUES ($1, $2, 'custom_field', $3::jsonb)",
        tenant_id,
        entity,
        json.dumps(payload),
    )
    invalidate_all_cached()


async def _admin() -> asyncpg.Connection:
    return await asyncpg.connect(ADMIN_DSN)


async def _create_company(app: FastAPI, name: str) -> dict[str, Any]:
    created = await _request(
        app, "POST", f"/api/v1/resource/{COMPANY}", json={"company_name": name}
    )
    assert created.status_code == 201, created.text
    return dict(created.json())


async def _create_widget(app: FastAPI, body: dict[str, Any]) -> dict[str, Any]:
    created = await _request(app, "POST", f"/api/v1/resource/{WIDGET}", json=body)
    assert created.status_code == 201, created.text
    return dict(created.json())


async def test_cross_tenant_link_rejected_on_create(shop: dict[str, Any]) -> None:
    """Linking to another tenant's record fails on create (acceptance)."""
    admin = await _admin()
    try:
        await _add_custom_field(admin, shop["tenant_a"]["tenant_id"], WIDGET, WIDGET_LINK)
        app_a = _app_for(shop["tenant_a"])
        app_b = _app_for(shop["tenant_b"])
        company_b = await _create_company(app_b, "Foreign Co")
        company_a = await _create_company(app_a, "Local Co")

        bad = await _request(
            app_a,
            "POST",
            f"/api/v1/resource/{WIDGET}",
            json={
                "widget_name": "Cross Tenant",
                "status": "Lead",
                "primary_company": company_b["id"],
            },
        )
        assert bad.status_code == 400, bad.text
        payload = bad.json()
        assert payload.get("errors"), payload
        assert any(error.get("field") == "primary_company" for error in payload["errors"]), payload

        good = await _request(
            app_a,
            "POST",
            f"/api/v1/resource/{WIDGET}",
            json={
                "widget_name": "Own Tenant",
                "status": "Lead",
                "primary_company": company_a["id"],
            },
        )
        assert good.status_code == 201, good.text
        assert good.json()["primary_company"] == company_a["id"]
    finally:
        await admin.close()


async def test_cross_tenant_link_rejected_on_update(shop: dict[str, Any]) -> None:
    """Linking to another tenant's record fails on update (acceptance)."""
    admin = await _admin()
    try:
        await _add_custom_field(admin, shop["tenant_a"]["tenant_id"], WIDGET, WIDGET_LINK)
        app_a = _app_for(shop["tenant_a"])
        app_b = _app_for(shop["tenant_b"])
        company_b = await _create_company(app_b, "Foreign Co")
        company_a = await _create_company(app_a, "Local Co")
        customer = await _create_widget(
            app_a,
            {
                "widget_name": "Switch Me",
                "status": "Lead",
                "primary_company": company_a["id"],
            },
        )

        bad = await _request(
            app_a,
            "PATCH",
            f"/api/v1/resource/{WIDGET}/{customer['id']}",
            json={"version": customer["version"], "primary_company": company_b["id"]},
        )
        assert bad.status_code == 400, bad.text
        assert any(
            error.get("field") == "primary_company" for error in bad.json().get("errors", [])
        ), bad.text

        reread = await _request(app_a, "GET", f"/api/v1/resource/{WIDGET}/{customer['id']}")
        assert reread.status_code == 200
        assert reread.json()["primary_company"] == company_a["id"]
    finally:
        await admin.close()


async def test_link_to_record_without_grant_is_rejected(shop: dict[str, Any]) -> None:
    """A caller with no read grant on the target entity cannot link to it.

    The rejection is a 400 naming the link field — the same as a missing or
    foreign row — so writes never reveal which linked rows exist.
    """
    admin = await _admin()
    try:
        await _add_custom_field(admin, shop["tenant_a"]["tenant_id"], WIDGET, WIDGET_LINK)
        app_a = _app_for(shop["tenant_a"])
        seller_app = _app_for({**shop["seller_a"], "roles": ["Sales User"]})
        company = await _create_company(app_a, "Gated Co")

        # Sales User holds Customer rights but no read grant on core.Company.
        # Like every other validation failure this is a 400 naming the field.
        denied = await _request(
            seller_app,
            "POST",
            f"/api/v1/resource/{WIDGET}",
            json={
                "widget_name": "No Grant",
                "status": "Lead",
                "primary_company": company["id"],
            },
        )
        assert denied.status_code == 400, denied.text
        assert any(
            error.get("field") == "primary_company" for error in denied.json().get("errors", [])
        ), denied.text
    finally:
        await admin.close()


async def test_link_hidden_by_record_rule_is_rejected(shop: dict[str, Any]) -> None:
    """A record the caller's record rules hide cannot be linked to."""
    admin = await _admin()
    try:
        await _add_custom_field(admin, shop["tenant_a"]["tenant_id"], WIDGET, WIDGET_LINK)
        app_a = _app_for(shop["tenant_a"])
        hidden = await _create_company(app_a, "Hidden Co")
        visible = await _create_company(app_a, "Visible Co")
        await admin.execute(
            "INSERT INTO meta.record_rule"
            " (entity_key, module, roles, apply_to, filter, is_active)"
            " VALUES ($1, '__test__', $2, $3, $4::jsonb, TRUE)",
            COMPANY,
            ["Tenant Admin"],
            ["read", "write"],
            json.dumps({"field": "company_name", "op": "!=", "value": "Hidden Co"}),
        )
        invalidate_all_cached()

        bad = await _request(
            app_a,
            "POST",
            f"/api/v1/resource/{WIDGET}",
            json={
                "widget_name": "Hidden Link",
                "status": "Lead",
                "primary_company": hidden["id"],
            },
        )
        assert bad.status_code == 400, bad.text

        good = await _request(
            app_a,
            "POST",
            f"/api/v1/resource/{WIDGET}",
            json={
                "widget_name": "Visible Link",
                "status": "Lead",
                "primary_company": visible["id"],
            },
        )
        assert good.status_code == 201, good.text
    finally:
        await admin.execute("DELETE FROM meta.record_rule WHERE module = '__test__'")
        invalidate_all_cached()
        await admin.close()


async def test_dot_path_filter_and_order(shop: dict[str, Any]) -> None:
    """One-level dot paths filter and sort through a declared link field."""
    admin = await _admin()
    try:
        await _add_custom_field(admin, shop["tenant_a"]["tenant_id"], WIDGET, WIDGET_LINK)
        app_a = _app_for(shop["tenant_a"])
        acme = await _create_company(app_a, "Acme")
        globex = await _create_company(app_a, "Globex")
        await _create_widget(
            app_a,
            {"widget_name": "Beta", "status": "Lead", "primary_company": globex["id"]},
        )
        await _create_widget(
            app_a,
            {"widget_name": "Alpha", "status": "Lead", "primary_company": acme["id"]},
        )

        filtered = await _request(
            app_a,
            "GET",
            f"/api/v1/resource/{WIDGET}",
            params={
                "filters": json.dumps(
                    {"field": "primary_company.company_name", "op": "=", "value": "Acme"}
                )
            },
        )
        assert filtered.status_code == 200, filtered.text
        items = filtered.json()["items"]
        assert [item["widget_name"] for item in items] == ["Alpha"], items

        ordered = await _request(
            app_a,
            "GET",
            f"/api/v1/resource/{WIDGET}",
            params={"order_by": "primary_company.company_name", "limit": 1},
        )
        assert ordered.status_code == 200, ordered.text
        first = ordered.json()
        assert [item["widget_name"] for item in first["items"]] == ["Alpha"]
        assert first["next_cursor"], first

        second = await _request(
            app_a,
            "GET",
            f"/api/v1/resource/{WIDGET}",
            params={
                "order_by": "primary_company.company_name",
                "limit": 1,
                "cursor": first["next_cursor"],
            },
        )
        assert second.status_code == 200, second.text
        assert [item["widget_name"] for item in second.json()["items"]] == ["Beta"]
    finally:
        await admin.close()


async def test_two_level_dot_path_filter(shop: dict[str, Any]) -> None:
    """Two-level dot paths follow two declared links."""
    admin = await _admin()
    try:
        await _add_custom_field(admin, shop["tenant_a"]["tenant_id"], WIDGET, WIDGET_LINK)
        await _add_custom_field(admin, shop["tenant_a"]["tenant_id"], COMPANY, COMPANY_LINK)
        app_a = _app_for(shop["tenant_a"])
        contact = await _create_widget(app_a, {"widget_name": "Contact", "status": "Lead"})
        home = await _create_company(app_a, "Home Co")
        patched_home = await _request(
            app_a,
            "PATCH",
            f"/api/v1/resource/{COMPANY}/{home['id']}",
            json={"version": home["version"], "hq_contact": contact["id"]},
        )
        assert patched_home.status_code == 200, patched_home.text
        await _create_widget(
            app_a,
            {
                "widget_name": "Linked",
                "status": "Lead",
                "primary_company": home["id"],
            },
        )

        filtered = await _request(
            app_a,
            "GET",
            f"/api/v1/resource/{WIDGET}",
            params={
                "filters": json.dumps(
                    {
                        "field": "primary_company.hq_contact.widget_name",
                        "op": "=",
                        "value": "Contact",
                    }
                )
            },
        )
        assert filtered.status_code == 200, filtered.text
        items = filtered.json()["items"]
        assert [item["widget_name"] for item in items] == ["Linked"], items
    finally:
        await admin.close()


async def test_dot_path_rejects_unreadable_field(shop: dict[str, Any]) -> None:
    """A dot-path filter on a field above the caller's permlevel is a 400."""
    admin = await _admin()
    try:
        await _add_custom_field(admin, shop["tenant_a"]["tenant_id"], WIDGET, WIDGET_LINK)
        app_a = _app_for(shop["tenant_a"])
        company = await _create_company(app_a, "Secret Co")
        await _create_widget(
            app_a,
            {
                "widget_name": "Secret Customer",
                "status": "Lead",
                "primary_company": company["id"],
            },
        )
        await admin.execute(
            "UPDATE meta.field SET permlevel = 1 WHERE entity_key = $1 AND fieldname = $2",
            COMPANY,
            "company_name",
        )
        invalidate_all_cached()

        denied = await _request(
            app_a,
            "GET",
            f"/api/v1/resource/{WIDGET}",
            params={
                "filters": json.dumps(
                    {
                        "field": "primary_company.company_name",
                        "op": "=",
                        "value": "Secret Co",
                    }
                )
            },
        )
        assert denied.status_code == 400, denied.text
    finally:
        await admin.execute(
            "UPDATE meta.field SET permlevel = 0 WHERE entity_key = $1 AND fieldname = $2",
            COMPANY,
            "company_name",
        )
        invalidate_all_cached()
        await admin.close()


async def test_dot_path_rejects_identifier_injection(shop: dict[str, Any]) -> None:
    """Hostile dot-path segments are 400s and change nothing."""
    admin = await _admin()
    try:
        await _add_custom_field(admin, shop["tenant_a"]["tenant_id"], WIDGET, WIDGET_LINK)
        app_a = _app_for(shop["tenant_a"])
        hostile_filters = [
            "primary_company.company_name; DROP TABLE core.company",
            "primary_company.`company_name`",
            "primary_company.company_name ",
            "primary_company..company_name",
            "primary_company.company_name.extra.level",
            ".primary_company.company_name",
        ]
        for hostile in hostile_filters:
            denied = await _request(
                app_a,
                "GET",
                f"/api/v1/resource/{WIDGET}",
                params={"filters": json.dumps({"field": hostile, "op": "=", "value": "x"})},
            )
            assert denied.status_code == 400, hostile

        denied_order = await _request(
            app_a,
            "GET",
            f"/api/v1/resource/{WIDGET}",
            params={"order_by": "primary_company.company_name;DROP"},
        )
        assert denied_order.status_code == 400, denied_order.text

        intact = await _request(app_a, "GET", f"/api/v1/resource/{WIDGET}")
        assert intact.status_code == 200, intact.text
    finally:
        await admin.close()


async def test_dynamic_link_resolves_entity_key(shop: dict[str, Any]) -> None:
    """dynamic_link reads its entity key from the sibling column."""
    admin = await _admin()
    try:
        tenant_id = shop["tenant_a"]["tenant_id"]
        await _add_custom_field(admin, tenant_id, WIDGET, PARTY_TYPE_FIELD)
        await _add_custom_field(admin, tenant_id, WIDGET, PARTY_FIELD)
        app_a = _app_for(shop["tenant_a"])
        company = await _create_company(app_a, "Party Co")

        good = await _create_widget(
            app_a,
            {
                "widget_name": "Party Customer",
                "status": "Lead",
                "party_type": COMPANY,
                "party": company["id"],
            },
        )
        assert good["party"] == company["id"]
        assert good["party_type"] == COMPANY

        for bad_type in ("nope.Ghost", "not-an-entity", ""):
            bad = await _request(
                app_a,
                "POST",
                f"/api/v1/resource/{WIDGET}",
                json={
                    "widget_name": "Bad Party",
                    "status": "Lead",
                    "party_type": bad_type,
                    "party": company["id"],
                },
            )
            assert bad.status_code == 400, (bad_type, bad.text)

        missing_sibling = await _request(
            app_a,
            "POST",
            f"/api/v1/resource/{WIDGET}",
            json={
                "widget_name": "No Sibling",
                "status": "Lead",
                "party": company["id"],
            },
        )
        assert missing_sibling.status_code == 400, missing_sibling.text
    finally:
        await admin.close()


async def test_dynamic_link_rejects_disabled_entity(shop: dict[str, Any]) -> None:
    """A dynamic link to a disabled entity is a 400."""
    admin = await _admin()
    try:
        tenant_id = shop["tenant_a"]["tenant_id"]
        await _add_custom_field(admin, tenant_id, WIDGET, PARTY_TYPE_FIELD)
        await _add_custom_field(admin, tenant_id, WIDGET, PARTY_FIELD)
        app_a = _app_for(shop["tenant_a"])
        company = await _create_company(app_a, "Party Co")
        await admin.execute("UPDATE meta.entity SET is_active = false WHERE key = $1", COMPANY)
        invalidate_all_cached()

        bad = await _request(
            app_a,
            "POST",
            f"/api/v1/resource/{WIDGET}",
            json={
                "widget_name": "Disabled Party",
                "status": "Lead",
                "party_type": COMPANY,
                "party": company["id"],
            },
        )
        assert bad.status_code == 400, bad.text
    finally:
        await admin.execute("UPDATE meta.entity SET is_active = true WHERE key = $1", COMPANY)
        invalidate_all_cached()
        await admin.close()


async def test_search_returns_only_readable_fields(shop: dict[str, Any]) -> None:
    """Search returns id/name plus readable search fields — nothing else."""
    admin = await _admin()
    try:
        app_a = _app_for(shop["tenant_a"])
        app_b = _app_for(shop["tenant_b"])
        await _create_widget(
            app_a,
            {
                "widget_name": "Acme Searchable",
                "status": "Lead",
                "email": "a@test.example",
            },
        )
        await _create_widget(
            app_b,
            {
                "widget_name": "Acme Searchable",
                "status": "Lead",
                "email": "b@test.example",
            },
        )

        found = await _request(
            app_a, "GET", f"/api/v1/resource/{WIDGET}/search", params={"q": "Acme"}
        )
        assert found.status_code == 200, found.text
        items = found.json()["items"]
        assert len(items) == 1, items
        assert items[0]["widget_name"] == "Acme Searchable"
        assert items[0]["email"] == "a@test.example"
        assert set(items[0]) <= {"id", "name", "widget_name", "email"}, items

        empty = await _request(
            app_a, "GET", f"/api/v1/resource/{WIDGET}/search", params={"q": "  "}
        )
        assert empty.status_code == 200, empty.text
        assert empty.json() == {"items": []}
    finally:
        await admin.close()
