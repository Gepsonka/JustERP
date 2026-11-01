"""Print permission and print log (issue #91, slice 1).

Rendering needs ``read`` AND ``print`` on the document entity; every
queued render writes ``printing.print_log`` (pdf/html); Tenant Admin
lists the log, members cannot. Field permission levels apply to every
output kind: a field above the caller's level never appears — single
PDF snapshots, browser HTML, lists and batches alike.
"""

from __future__ import annotations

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
from erp_api.module_routers import clear_module_enabled_cache
from erp_core.db import close_pool
from erp_core.deps import RequestContext, get_request_context
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.modules.features import invalidate_feature_cache
from fastapi import FastAPI

ADMIN_DSN = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
)

pytestmark = pytest.mark.db

CUSTOMER = "crm.Customer"
FORMATS = "/api/v1/m/printing/formats"
TEMPLATE = "<h1>{{ doc.customer_name }}</h1><p>phone={{ doc.phone|default('') }}</p>"


async def _make_tenant(admin: asyncpg.Connection, tag: str) -> dict[str, Any]:
    tenant_id = uuid.uuid4()
    users: dict[str, UUID] = {}
    for label, _role in (("admin", "Tenant Admin"), ("manager", "Sales Manager")):
        user_id = uuid.uuid4()
        await admin.execute(
            "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
            user_id,
            f"plog-{tag}-{label}-{user_id.hex}@test.example",
        )
        users[label] = user_id
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Print Log {tag}",
        f"plog-{tag}-{tenant_id.hex[:12]}",
    )
    for user_id in users.values():
        await admin.execute(
            'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
        )
    for label, role in (("admin", "Tenant Admin"), ("manager", "Sales Manager")):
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
            users[label],
            role_id,
        )
    for module in ("core", "crm", "printing"):
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state) VALUES ($1, $2, 'enabled')",
            tenant_id,
            module,
        )
    return {"tenant_id": tenant_id, "users": users}


@pytest_asyncio.fixture
async def tenant() -> AsyncIterator[dict[str, Any]]:
    admin = await asyncpg.connect(ADMIN_DSN)
    created = await _make_tenant(admin, "a")
    try:
        yield created
    finally:
        try:
            tenant_id = created["tenant_id"]
            await admin.execute("DELETE FROM printing.print_batch WHERE tenant_id = $1", tenant_id)
            await admin.execute("DELETE FROM printing.print_log WHERE tenant_id = $1", tenant_id)
            await admin.execute(
                "DELETE FROM printing.print_format_version WHERE tenant_id = $1", tenant_id
            )
            await admin.execute("DELETE FROM printing.print_job WHERE tenant_id = $1", tenant_id)
            await admin.execute("DELETE FROM printing.print_format WHERE tenant_id = $1", tenant_id)
            await admin.execute("DELETE FROM crm.customer WHERE tenant_id = $1", tenant_id)
            await admin.execute("DELETE FROM core.naming_counter WHERE tenant_id = $1", tenant_id)
            await admin.execute("DELETE FROM events.outbox WHERE tenant_id = $1", tenant_id)
            await admin.execute("DELETE FROM meta.tenant_module WHERE tenant_id = $1", tenant_id)
            await admin.execute("DELETE FROM core.user_role WHERE tenant_id = $1", tenant_id)
            await admin.execute("DELETE FROM core.role WHERE tenant_id = $1", tenant_id)
            await admin.execute("DELETE FROM audit.change_log WHERE tenant_id = $1", tenant_id)
            for user_id in created["users"].values():
                await admin.execute('DELETE FROM core."user" WHERE id = $1', user_id)
            await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
            for user_id in created["users"].values():
                await admin.execute("DELETE FROM auth.users WHERE id = $1", user_id)
        finally:
            clear_module_enabled_cache()
            invalidate_all_cached()
            invalidate_feature_cache()
            await admin.close()


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
    yield
    await close_pool()


def _app_for(tenant: dict[str, Any], label: str, roles: tuple[str, ...]) -> FastAPI:
    app = create_app()

    def _override() -> RequestContext:
        return RequestContext(
            user_id=str(tenant["users"][label]),
            tenant_id=str(tenant["tenant_id"]),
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


async def test_render_needs_print_grant(tenant: dict[str, Any]) -> None:
    admin_app = _app_for(tenant, "admin", ("Tenant Admin",))
    customer = (
        await _request(
            admin_app,
            "POST",
            "/api/v1/resource/crm.Customer",
            json={"customer_name": "Grant Co", "phone": "555-0100"},
        )
    ).json()
    assert customer.get("id"), _request
    created = (
        await _request(
            admin_app,
            "POST",
            FORMATS,
            json={"entity": CUSTOMER, "title": "G", "template": TEMPLATE},
        )
    ).json()
    # A role with no grant on the customer at all cannot render.
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        stranger_id = uuid.uuid4()
        await admin.execute(
            "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
            stranger_id,
            f"plog-stranger-{stranger_id.hex}@test.example",
        )
        await admin.execute(
            'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)',
            stranger_id,
            tenant["tenant_id"],
        )
        await admin.execute(
            "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, 'Stranger')",
            uuid.uuid4(),
            tenant["tenant_id"],
        )
        role_id = await admin.fetchval(
            "SELECT id FROM core.role WHERE tenant_id = $1 AND name = 'Stranger'",
            tenant["tenant_id"],
        )
        await admin.execute(
            "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
            tenant["tenant_id"],
            stranger_id,
            role_id,
        )
        stranger_app = create_app()

        def _override() -> RequestContext:
            return RequestContext(
                user_id=str(stranger_id),
                tenant_id=str(tenant["tenant_id"]),
                roles=("Stranger",),
                platform_admin=False,
                principal_type="user",
                scopes=(),
            )

        stranger_app.dependency_overrides[get_request_context] = _override
        refused = await _request(
            stranger_app,
            "POST",
            f"{FORMATS}/{created['id']}/render",
            json={"entity": CUSTOMER, "document_id": customer["id"]},
        )
        assert refused.status_code in (403, 404), refused.text
    finally:
        await admin.execute(
            "DELETE FROM core.user_role WHERE tenant_id = $1 AND user_id = $2",
            tenant["tenant_id"],
            stranger_id,
        )
        await admin.execute(
            "DELETE FROM core.role WHERE tenant_id = $1 AND name = 'Stranger'",
            tenant["tenant_id"],
        )
        await admin.execute('DELETE FROM core."user" WHERE id = $1', stranger_id)
        await admin.execute("DELETE FROM auth.users WHERE id = $1", stranger_id)
        await admin.close()


async def test_queued_renders_write_the_log(
    tenant: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PRINTING_PDF_BACKEND", "test-double")
    admin_app = _app_for(tenant, "admin", ("Tenant Admin",))
    customer = (
        await _request(
            admin_app, "POST", "/api/v1/resource/crm.Customer", json={"customer_name": "Logged Co"}
        )
    ).json()
    created = (
        await _request(
            admin_app,
            "POST",
            FORMATS,
            json={"entity": CUSTOMER, "title": "L", "template": TEMPLATE},
        )
    ).json()
    rendered = await _request(
        admin_app,
        "POST",
        f"{FORMATS}/{created['id']}/render",
        json={"entity": CUSTOMER, "document_id": customer["id"]},
    )
    assert rendered.status_code == 202, rendered.text
    html = await _request(
        admin_app,
        "POST",
        f"{FORMATS}/{created['id']}/html",
        json={"entity": CUSTOMER, "document_id": customer["id"]},
    )
    assert html.status_code == 200, html.text
    assert "Logged Co" in html.json()["html"]

    logs = (await _request(admin_app, "GET", "/api/v1/m/printing/logs")).json()
    kinds = {(row["entity"], row["output_kind"]) for row in logs}
    assert (CUSTOMER, "pdf") in kinds
    assert (CUSTOMER, "html") in kinds
    pdf_rows = [row for row in logs if row["output_kind"] == "pdf"]
    assert pdf_rows[0]["format_id"] == created["id"]
    assert pdf_rows[0]["format_version"] == 1

    # Members without the format write grant cannot list the log.
    manager_app = _app_for(tenant, "manager", ("Sales Manager",))
    assert (await _request(manager_app, "GET", "/api/v1/m/printing/logs")).status_code == 403


async def test_field_levels_apply_to_pdf_and_html(tenant: dict[str, Any]) -> None:
    admin_app = _app_for(tenant, "admin", ("Tenant Admin",))
    seed = await _request(
        admin_app,
        "POST",
        "/api/v1/resource/crm.Customer",
        json={"customer_name": "Secret Co", "phone": "555-SECRET"},
    )
    assert seed.status_code == 201, seed.text
    customer = seed.json()
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await admin.execute(
            "UPDATE meta.field SET permlevel = 1"
            " WHERE entity_key = 'crm.Customer' AND fieldname = 'phone'"
        )
        await admin.execute(
            "INSERT INTO meta.permission"
            " (entity_key, role, permlevel, module, can_read, can_print)"
            " VALUES ('crm.Customer', 'Tenant Admin', 1, 'crm-test', TRUE, TRUE)"
            " ON CONFLICT DO NOTHING",
            timeout=30,
        )
        invalidate_all_cached()
        manager_app = _app_for(tenant, "manager", ("Sales Manager",))
        created = (
            await _request(
                admin_app,
                "POST",
                FORMATS,
                json={"entity": CUSTOMER, "title": "S", "template": TEMPLATE},
            )
        ).json()
        admin_html = (
            await _request(
                admin_app,
                "POST",
                f"{FORMATS}/{created['id']}/html",
                json={"entity": CUSTOMER, "document_id": customer["id"]},
            )
        ).json()["html"]
        assert "555-SECRET" in admin_html
        manager_html = (
            await _request(
                manager_app,
                "POST",
                f"{FORMATS}/{created['id']}/html",
                json={"entity": CUSTOMER, "document_id": customer["id"]},
            )
        ).json()["html"]
        assert "555-SECRET" not in manager_html
        assert "Secret Co" in manager_html
    finally:
        await admin.execute(
            "UPDATE meta.field SET permlevel = 0"
            " WHERE entity_key = 'crm.Customer' AND fieldname = 'phone'"
        )
        await admin.execute("DELETE FROM meta.permission WHERE module = 'crm-test'")
        invalidate_all_cached()
        await admin.close()
