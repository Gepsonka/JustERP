"""Printing module API tests (issue #51).

End-to-end coverage of ``/api/v1/m/printing/...`` from the installed
``justerp-module-printing`` package: format CRUD with Tenant Admin /
member grants, the module-format layering rule (system rows are never
deleted), permission-filtered previews, idempotent renders, cross-tenant
404s, per-requester job visibility, and the graceful 503 when PDF
rendering is unavailable. Needs the branch database with ``core``,
``crm`` and ``printing`` installed.
"""

from __future__ import annotations

import json
import os
import sys
import uuid
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import asyncpg
import httpx
import pytest
import pytest_asyncio
from erp_core.data import insert
from erp_core.db import close_pool
from erp_core.deps import RequestContext, get_request_context
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.modules.features import invalidate_feature_cache
from erp_core.testing import (
    clear_module_enabled_cache,
    create_app,
    create_identity_user,
    delete_identity_user,
)
from fastapi import FastAPI

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")

pytestmark = pytest.mark.db

CUSTOMER = "crm.Customer"
FORMATS = "/api/v1/m/printing/formats"
TEMPLATE = "<h1>{{ doc.customer_name }}</h1><p>{{ tenant.name }}</p>"


async def _make_member(admin: asyncpg.Connection, tag: str, roles: list[str]) -> dict[str, Any]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    await create_identity_user(admin, user_id, f"prt-{tag}-{user_id.hex}@test.example")
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Print {tag}",
        f"prt-{tag}-{tenant_id.hex[:12]}",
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
    await create_identity_user(admin, user_id, f"prt-{tag}-{user_id.hex}@test.example")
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
    return {"tenant_id": tenant_id, "user_id": user_id}


@pytest_asyncio.fixture
async def tenants() -> AsyncIterator[dict[str, Any]]:
    admin = await asyncpg.connect(ADMIN_DSN)
    shop = await _make_member(admin, "shop", ["Tenant Admin"])
    tenant_id = shop["tenant_id"]
    seller = await _add_user(admin, tenant_id, "seller", "Sales User")
    visitor = await _add_user(admin, tenant_id, "visitor", "Visitor")
    other = await _make_member(admin, "other", ["Tenant Admin"])
    # A tenant with only ``core`` + ``crm`` enabled: printing routes 404.
    noprint = await _make_member(admin, "noprint", ["Tenant Admin"])
    for tenant, modules in (
        (tenant_id, ("core", "crm", "printing")),
        (other["tenant_id"], ("core", "crm", "printing")),
        (noprint["tenant_id"], ("core", "crm")),
    ):
        for module in modules:
            await admin.execute(
                "INSERT INTO meta.tenant_module (tenant_id, module, state)"
                " VALUES ($1, $2, 'enabled')",
                tenant,
                module,
            )
    try:
        yield {
            "tenant_id": tenant_id,
            "users": {
                "admin": {"tenant_id": tenant_id, "user_id": shop["user_id"]},
                "seller": seller,
                "visitor": visitor,
            },
            "other": other,
            "noprint": noprint,
        }
    finally:
        try:
            for tenant in (tenant_id, other["tenant_id"], noprint["tenant_id"]):
                await admin.execute("DELETE FROM printing.print_job WHERE tenant_id = $1", tenant)
                await admin.execute(
                    "DELETE FROM printing.print_format WHERE tenant_id = $1", tenant
                )
                await admin.execute("DELETE FROM crm.customer WHERE tenant_id = $1", tenant)
                await admin.execute("DELETE FROM core.company WHERE tenant_id = $1", tenant)
                await admin.execute("DELETE FROM core.naming_counter WHERE tenant_id = $1", tenant)
                await admin.execute("DELETE FROM events.outbox WHERE tenant_id = $1", tenant)
                await admin.execute("DELETE FROM meta.tenant_module WHERE tenant_id = $1", tenant)
                await admin.execute("DELETE FROM core.user_role WHERE tenant_id = $1", tenant)
                await admin.execute("DELETE FROM core.role WHERE tenant_id = $1", tenant)
                await admin.execute("DELETE FROM audit.change_log WHERE tenant_id = $1", tenant)
            for uid in (
                shop["user_id"],
                seller["user_id"],
                visitor["user_id"],
                other["user_id"],
                noprint["user_id"],
            ):
                await admin.execute('DELETE FROM core."user" WHERE id = $1', uid)
            for tenant in (tenant_id, other["tenant_id"], noprint["tenant_id"]):
                await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant)
            for uid in (
                shop["user_id"],
                seller["user_id"],
                visitor["user_id"],
                other["user_id"],
                noprint["user_id"],
            ):
                await delete_identity_user(admin, uid)
        finally:
            clear_module_enabled_cache()
            invalidate_all_cached()
            invalidate_feature_cache()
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


async def _seed_customer(app: FastAPI, name: str) -> dict[str, Any]:
    response = await _request(
        app,
        "POST",
        "/api/v1/resource/crm.Customer",
        json={"customer_name": name, "status": "Active"},
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _seed_format(app: FastAPI, title: str = "Standard", **overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "entity": CUSTOMER,
        "title": title,
        "template": TEMPLATE,
        "paper_size": "A4",
        "orientation": "portrait",
    }
    payload.update(overrides)
    response = await _request(app, "POST", FORMATS, json=payload)
    assert response.status_code == 201, response.text
    return response.json()


async def test_format_crud_and_member_read(tenants: dict[str, Any]) -> None:
    admin_app = _app_for(tenants["users"]["admin"], ("Tenant Admin",))
    created = await _seed_format(admin_app)
    assert created["entity"] == CUSTOMER
    assert created["template_version"] == 1
    assert created["is_system"] is False

    listed = await _request(admin_app, "GET", FORMATS, params={"entity": CUSTOMER})
    assert listed.status_code == 200, listed.text
    assert [row["id"] for row in listed.json()] == [created["id"]]

    # Members read but cannot create.
    seller_app = _app_for(tenants["users"]["seller"], ("Sales User",))
    assert (await _request(seller_app, "GET", FORMATS)).status_code == 200
    denied = await _request(
        seller_app, "POST", FORMATS, json={"entity": CUSTOMER, "title": "X", "template": "x"}
    )
    assert denied.status_code == 403, denied.text

    # Template edits bump the pinned version.
    updated = await _request(
        admin_app, "PATCH", f"{FORMATS}/{created['id']}", json={"template": "<p>v2</p>"}
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["template_version"] == 2
    untouched = await _request(
        admin_app, "PATCH", f"{FORMATS}/{created['id']}", json={"disabled": True}
    )
    assert untouched.json()["template_version"] == 2

    # Delete removes the tenant format.
    deleted = await _request(admin_app, "DELETE", f"{FORMATS}/{created['id']}")
    assert deleted.status_code == 204, deleted.text
    assert (await _request(admin_app, "GET", f"{FORMATS}/{created['id']}")).status_code == 404


async def test_default_flag_is_unique_per_entity(tenants: dict[str, Any]) -> None:
    admin_app = _app_for(tenants["users"]["admin"], ("Tenant Admin",))
    first = await _seed_format(admin_app, title="First", is_default=True)
    second = await _seed_format(admin_app, title="Second", is_default=True)
    first_row = await _request(admin_app, "GET", f"{FORMATS}/{first['id']}")
    assert first_row.json()["is_default"] is False
    assert (await _request(admin_app, "GET", f"{FORMATS}/{second['id']}")).json()[
        "is_default"
    ] is True


async def test_system_format_cannot_be_deleted(tenants: dict[str, Any]) -> None:
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        from erp_printing.fixtures import ensure_default_formats

        await ensure_default_formats(admin, tenant_id=tenants["tenant_id"])
    finally:
        await admin.close()
    admin_app = _app_for(tenants["users"]["admin"], ("Tenant Admin",))
    listed = await _request(admin_app, "GET", FORMATS, params={"entity": CUSTOMER})
    system = next(row for row in listed.json() if row["is_system"])
    refused = await _request(admin_app, "DELETE", f"{FORMATS}/{system['id']}")
    assert refused.status_code == 409, refused.text
    # Disable works; the default stays renderable until then.
    disabled = await _request(
        admin_app, "PATCH", f"{FORMATS}/{system['id']}", json={"disabled": True}
    )
    assert disabled.status_code == 200, disabled.text


async def test_format_fields_picker(tenants: dict[str, Any]) -> None:
    seller_app = _app_for(tenants["users"]["seller"], ("Sales User",))
    response = await _request(seller_app, "GET", f"{FORMATS}/fields", params={"entity": CUSTOMER})
    assert response.status_code == 200, response.text
    by_name = {field["name"]: field for field in response.json()}
    assert by_name["customer_name"]["label"] == "Customer name"
    assert by_name["status"]["type"] == "select"
    unknown = await _request(seller_app, "GET", f"{FORMATS}/fields", params={"entity": "nope.Nope"})
    assert unknown.status_code == 404


async def test_preview_renders_and_sanitises(tenants: dict[str, Any]) -> None:
    admin_app = _app_for(tenants["users"]["admin"], ("Tenant Admin",))
    customer = await _seed_customer(admin_app, "Acme Corp")
    created = await _seed_format(
        admin_app, template="<h1>{{ doc.customer_name }}</h1><script>alert(1)</script>"
    )
    response = await _request(
        admin_app,
        "POST",
        f"{FORMATS}/{created['id']}/preview",
        json={"entity": CUSTOMER, "document_id": customer["id"]},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert "Acme Corp" in body["html"]
    assert "<script>" not in body["html"]
    assert "default-src 'none'" in body["content_security_policy"]

    sample = await _request(
        admin_app,
        "POST",
        f"{FORMATS}/{created['id']}/preview",
        json={"entity": CUSTOMER, "sample": True},
    )
    assert sample.status_code == 200, sample.text
    assert "Sample" in sample.json()["html"]

    missing = await _request(
        admin_app,
        "POST",
        f"{FORMATS}/{created['id']}/preview",
        json={"entity": CUSTOMER, "document_id": str(uuid.uuid4())},
    )
    assert missing.status_code == 404
    assert (
        await _request(
            admin_app,
            "POST",
            f"{FORMATS}/{created['id']}/preview",
            json={"entity": CUSTOMER},
        )
    ).status_code == 400


async def test_preview_needs_document_read(tenants: dict[str, Any]) -> None:
    admin_app = _app_for(tenants["users"]["admin"], ("Tenant Admin",))
    customer = await _seed_customer(admin_app, "Hidden Gem")
    created = await _seed_format(admin_app)
    visitor_app = _app_for(tenants["users"]["visitor"], ("Visitor",))
    # No read grant on the customer at all: the gate refuses.
    refused = await _request(
        visitor_app,
        "POST",
        f"{FORMATS}/{created['id']}/preview",
        json={"entity": CUSTOMER, "document_id": customer["id"]},
    )
    assert refused.status_code in (403, 404), refused.text


async def test_record_rule_hides_document_from_preview_and_render(
    tenants: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PRINTING_PDF_BACKEND", "test-double")
    admin_app = _app_for(tenants["users"]["admin"], ("Tenant Admin",))
    owned = await _seed_customer(admin_app, "Owned Co")
    created = await _seed_format(admin_app)
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await admin.execute(
            "INSERT INTO meta.record_rule"
            " (entity_key, module, roles, apply_to, filter, is_active)"
            " VALUES ($1, 'printing-test', $2, $3, $4::jsonb, TRUE)",
            CUSTOMER,
            ["Sales User"],
            ["read"],
            json.dumps({"field": "customer_name", "op": "=", "value": "Nobody Matches This"}),
        )
        invalidate_all_cached()
        seller_app = _app_for(tenants["users"]["seller"], ("Sales User",))
        preview = await _request(
            seller_app,
            "POST",
            f"{FORMATS}/{created['id']}/preview",
            json={"entity": CUSTOMER, "document_id": owned["id"]},
        )
        assert preview.status_code == 404, preview.text
        render = await _request(
            seller_app,
            "POST",
            f"{FORMATS}/{created['id']}/render",
            json={"entity": CUSTOMER, "document_id": owned["id"]},
        )
        assert render.status_code == 404, render.text
    finally:
        await admin.execute("DELETE FROM meta.record_rule WHERE module = 'printing-test'")
        invalidate_all_cached()
        await admin.close()


async def test_render_is_idempotent_per_versions(
    tenants: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PRINTING_PDF_BACKEND", "test-double")
    admin_app = _app_for(tenants["users"]["admin"], ("Tenant Admin",))
    customer = await _seed_customer(admin_app, "Acme Corp")
    created = await _seed_format(admin_app)

    first = await _request(
        admin_app,
        "POST",
        f"{FORMATS}/{created['id']}/render",
        json={"entity": CUSTOMER, "document_id": customer["id"]},
    )
    assert first.status_code == 202, first.text
    assert first.json()["status"] == "queued"

    second = await _request(
        admin_app,
        "POST",
        f"{FORMATS}/{created['id']}/render",
        json={"entity": CUSTOMER, "document_id": customer["id"]},
    )
    assert second.json()["job_id"] == first.json()["job_id"]

    # A template edit pins a new version: the next render is a new job.
    await _request(admin_app, "PATCH", f"{FORMATS}/{created['id']}", json={"template": "<p>v2</p>"})
    third = await _request(
        admin_app,
        "POST",
        f"{FORMATS}/{created['id']}/render",
        json={"entity": CUSTOMER, "document_id": customer["id"]},
    )
    assert third.json()["job_id"] != first.json()["job_id"]

    # A document edit pins a new document version: another new job.
    edited = await _request(
        admin_app,
        "PATCH",
        f"/api/v1/resource/{CUSTOMER}/{customer['id']}",
        json={"phone": "555-0100", "version": customer["version"]},
    )
    assert edited.status_code == 200, edited.text
    fourth = await _request(
        admin_app,
        "POST",
        f"{FORMATS}/{created['id']}/render",
        json={"entity": CUSTOMER, "document_id": customer["id"]},
    )
    assert fourth.json()["job_id"] not in (first.json()["job_id"], third.json()["job_id"])

    # The render requests are on the queue for the worker.
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        queued = await admin.fetch(
            "SELECT msg_id FROM queue.q_long WHERE message->>'tenant_id' = $1"
            " AND message->>'handler' = 'printing.render_pdf'",
            str(tenants["tenant_id"]),
        )
        assert len(queued) >= 3
    finally:
        await admin.close()


async def test_losing_the_race_for_a_print_job_answers_the_winners(
    tenants: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The write layer's savepoint keeps the transaction usable for the read (issue #418)."""
    monkeypatch.setenv("PRINTING_PDF_BACKEND", "test-double")
    app = _app_for(tenants["users"]["admin"], ("Tenant Admin",))
    customer = await _seed_customer(app, "Race Corp")
    created = await _seed_format(app)
    winners: list[str] = []

    async def _beaten_to_it(
        connection: Any, table: Any, values: dict[str, Any], **options: Any
    ) -> Any:
        if values.get("status") == "queued" and not winners:
            other = await asyncpg.connect(ADMIN_DSN)
            try:
                winner = await insert(other, table, {**values, "name": "WINNER"}, **options)
                winners.append(str(winner["id"]))
            finally:
                await other.close()
        return await insert(connection, table, values, **options)

    monkeypatch.setattr("erp_printing.api.insert", _beaten_to_it)
    response = await _request(
        app,
        "POST",
        f"{FORMATS}/{created['id']}/render",
        json={"entity": CUSTOMER, "document_id": customer["id"]},
    )
    assert response.status_code == 202, response.text
    assert [response.json()["job_id"]] == winners


async def test_render_cross_tenant_is_404(
    tenants: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PRINTING_PDF_BACKEND", "test-double")
    admin_app = _app_for(tenants["users"]["admin"], ("Tenant Admin",))
    customer = await _seed_customer(admin_app, "Acme Corp")
    other_app = _app_for(tenants["other"], ("Tenant Admin",))
    other_format = await _seed_format(other_app, title="Other")
    # Tenant B's format cannot render tenant A's document.
    stolen = await _request(
        other_app,
        "POST",
        f"{FORMATS}/{other_format['id']}/render",
        json={"entity": CUSTOMER, "document_id": customer["id"]},
    )
    assert stolen.status_code == 404, stolen.text
    # Tenant A's format id is unknown in tenant B (the load is tenant-scoped).
    own = await _seed_format(admin_app, title="Own")
    foreign = await _request(other_app, "GET", f"{FORMATS}/{own['id']}")
    assert foreign.status_code == 404, foreign.text


async def test_render_unknown_format_is_404(
    tenants: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PRINTING_PDF_BACKEND", "test-double")
    admin_app = _app_for(tenants["users"]["admin"], ("Tenant Admin",))
    customer = await _seed_customer(admin_app, "Acme Corp")
    response = await _request(
        admin_app,
        "POST",
        f"{FORMATS}/{uuid.uuid4()}/render",
        json={"entity": CUSTOMER, "document_id": customer["id"]},
    )
    assert response.status_code == 404


async def test_render_disabled_format_conflicts(
    tenants: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PRINTING_PDF_BACKEND", "test-double")
    admin_app = _app_for(tenants["users"]["admin"], ("Tenant Admin",))
    customer = await _seed_customer(admin_app, "Acme Corp")
    created = await _seed_format(admin_app, disabled=True)
    response = await _request(
        admin_app,
        "POST",
        f"{FORMATS}/{created['id']}/render",
        json={"entity": CUSTOMER, "document_id": customer["id"]},
    )
    assert response.status_code == 409, response.text


async def test_job_visibility_is_requester_scoped(tenants: dict[str, Any]) -> None:
    admin_app = _app_for(tenants["users"]["admin"], ("Tenant Admin",))
    customer = await _seed_customer(admin_app, "Acme Corp")
    created = await _seed_format(admin_app)
    rendered = await _request(
        admin_app,
        "POST",
        f"{FORMATS}/{created['id']}/render",
        json={"entity": CUSTOMER, "document_id": customer["id"]},
    )
    job_id = rendered.json()["job_id"]
    # The seller (non-admin) cannot see the admin's job...
    seller_app = _app_for(tenants["users"]["seller"], ("Sales User",))
    assert (
        await _request(seller_app, "GET", f"/api/v1/m/printing/jobs/{job_id}")
    ).status_code == 404
    # ...but the admin can.
    assert (
        await _request(admin_app, "GET", f"/api/v1/m/printing/jobs/{job_id}")
    ).status_code == 200


async def test_permission_defaults_sync() -> None:
    from pathlib import Path

    from erp_core.metadata.sync import sync_module_metadata

    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        result = await sync_module_metadata(
            "printing", conn=admin, repo_root=Path(__file__).resolve().parents[3]
        )
        assert result.changed is False
        rows = await admin.fetch(
            "SELECT role, can_read, can_write, can_create, can_delete, can_print"
            " FROM meta.permission"
            " WHERE entity_key = 'printing.PrintFormat' AND is_active"
        )
        by_role = {row["role"]: dict(row) for row in rows}
        assert by_role["Tenant Admin"]["can_write"] is True
        assert by_role["Tenant Admin"]["can_delete"] is True
        assert by_role["Sales User"]["can_read"] is True
        assert by_role["Sales User"]["can_write"] is False
    finally:
        await admin.close()


async def test_module_disabled_is_404(tenants: dict[str, Any]) -> None:
    noprint_app = _app_for(tenants["noprint"], ("Tenant Admin",))
    assert (await _request(noprint_app, "GET", FORMATS)).status_code == 404


async def test_unavailable_storage_is_503(
    tenants: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    admin_app = _app_for(tenants["users"]["admin"], ("Tenant Admin",))
    customer = await _seed_customer(admin_app, "Acme Corp")
    created = await _seed_format(admin_app)
    monkeypatch.delenv("S3_ENDPOINT_URL", raising=False)
    monkeypatch.delenv("S3_BUCKET", raising=False)
    invalidate_feature_cache()
    try:
        response = await _request(
            admin_app,
            "POST",
            f"{FORMATS}/{created['id']}/render",
            json={"entity": CUSTOMER, "document_id": customer["id"]},
        )
        assert response.status_code == 503, response.text
        assert "file storage (S3)" in response.text
    finally:
        invalidate_feature_cache()


async def test_pango_missing_degrades_with_precise_reason(
    tenants: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Pango-less host degrades ``printing.render`` naming Pango, not generically."""
    admin_app = _app_for(tenants["users"]["admin"], ("Tenant Admin",))
    customer = await _seed_customer(admin_app, "Acme Corp")
    created = await _seed_format(admin_app)
    monkeypatch.setenv("PRINTING_PDF_BACKEND", "weasyprint")
    # ``import weasyprint`` halts: the real import raises on Pango-less hosts.
    monkeypatch.setitem(sys.modules, "weasyprint", None)
    invalidate_feature_cache()
    try:
        response = await _request(
            admin_app,
            "POST",
            f"{FORMATS}/{created['id']}/render",
            json={"entity": CUSTOMER, "document_id": customer["id"]},
        )
        assert response.status_code == 503, response.text
        assert "Pango" in response.text
    finally:
        invalidate_feature_cache()


async def test_save_validates_template_syntax(tenants: dict[str, Any]) -> None:
    """Broken templates fail at save (400), in the child — never the loop."""
    admin_app = _app_for(tenants["users"]["admin"], ("Tenant Admin",))
    bad = await _request(
        admin_app,
        "POST",
        FORMATS,
        json={"entity": CUSTOMER, "title": "Broken", "template": "Hello {{ doc.name "},
    )
    assert bad.status_code == 400, bad.text
    assert "invalid template" in bad.text

    created = await _seed_format(admin_app, title="Fixable")
    refused = await _request(
        admin_app, "PATCH", f"{FORMATS}/{created['id']}", json={"template": "{% if x %}"}
    )
    assert refused.status_code == 400, refused.text


async def test_preview_formats_with_the_company_language(tenants: dict[str, Any]) -> None:
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await admin.execute(
            "INSERT INTO core.company (id, tenant_id, name, company_name, country, language)"
            " VALUES ($1, $2, 'COMP-PRT-HU', 'Acme Kft', 'HU', 'hu')",
            uuid.uuid4(),
            tenants["tenant_id"],
        )
    finally:
        await admin.close()
    admin_app = _app_for(tenants["users"]["admin"], ("Tenant Admin",))
    created = await _seed_format(
        admin_app,
        template=(
            '{{ "2026-03-04"|format_date }}|'
            '{{ 301.5|format_currency("HUF") }}|'
            '{{ "2026-03-04T10:30:00"|format_datetime }}'
        ),
    )
    response = await _request(
        admin_app,
        "POST",
        f"{FORMATS}/{created['id']}/preview",
        json={"entity": CUSTOMER, "sample": True},
    )
    assert response.status_code == 200, response.text
    html = response.json()["html"]
    assert "2026. márc. 4." in html
    assert "301,50" in html
    assert "10:30" in html
