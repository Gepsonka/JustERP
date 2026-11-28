"""Printing worker job tests (issue #51): the full render path.

A customer is rendered through the real API (permission-filtered snapshot
pinned on the job row), then the real ``printing.render_pdf`` event
handler runs inside an engine transaction and stores the PDF in the
branch RustFS. Asserts: the job finishes, the bytes are a real PDF, the
API serves a presigned download, redelivery skips, and a hostile
template fails the job with the error recorded.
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
from erp_core.db import close_pool, engine_transaction_for_job, get_pool
from erp_core.deps import RequestContext, get_request_context
from erp_core.events import WorkerEvent
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.modules.features import invalidate_feature_cache
from erp_printing.jobs import render_pdf
from erp_worker.runner import HandlerContext
from fastapi import FastAPI

ADMIN_DSN = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
)

pytestmark = pytest.mark.db

CUSTOMER = "crm.Customer"
FORMATS = "/api/v1/m/printing/formats"
TEMPLATE = "<h1>{{ doc.customer_name }}</h1><p>{{ tenant.name }}</p>"


async def _make_member(admin: asyncpg.Connection, tag: str, roles: list[str]) -> dict[str, Any]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
        user_id,
        f"prtjob-{tag}-{user_id.hex}@test.example",
    )
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Print Job {tag}",
        f"prtjob-{tag}-{tenant_id.hex[:12]}",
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


@pytest_asyncio.fixture
async def tenant() -> AsyncIterator[dict[str, Any]]:
    admin = await asyncpg.connect(ADMIN_DSN)
    member = await _make_member(admin, "job", ["Tenant Admin"])
    tenant_id = member["tenant_id"]
    for module in ("core", "crm", "printing"):
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state) VALUES ($1, $2, 'enabled')",
            tenant_id,
            module,
        )
    try:
        yield member
    finally:
        try:
            await admin.execute("DELETE FROM printing.print_job WHERE tenant_id = $1", tenant_id)
            await admin.execute("DELETE FROM printing.print_format WHERE tenant_id = $1", tenant_id)
            await admin.execute("DELETE FROM crm.customer WHERE tenant_id = $1", tenant_id)
            await admin.execute("DELETE FROM core.company WHERE tenant_id = $1", tenant_id)
            await admin.execute("DELETE FROM core.naming_counter WHERE tenant_id = $1", tenant_id)
            await admin.execute("DELETE FROM events.outbox WHERE tenant_id = $1", tenant_id)
            await admin.execute(
                "DELETE FROM events.handler_deliveries WHERE tenant_id = $1", tenant_id
            )
            await admin.execute("DELETE FROM meta.tenant_module WHERE tenant_id = $1", tenant_id)
            await admin.execute("DELETE FROM core.user_role WHERE tenant_id = $1", tenant_id)
            await admin.execute("DELETE FROM core.role WHERE tenant_id = $1", tenant_id)
            await admin.execute("DELETE FROM audit.change_log WHERE tenant_id = $1", tenant_id)
            await admin.execute('DELETE FROM core."user" WHERE id = $1', member["user_id"])
            await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
            await admin.execute("DELETE FROM auth.users WHERE id = $1", member["user_id"])
        finally:
            clear_module_enabled_cache()
            invalidate_all_cached()
            invalidate_feature_cache()
            await admin.close()


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
    yield
    await close_pool()


def _app_for(member: dict[str, Any]) -> FastAPI:
    app = create_app()

    def _override() -> RequestContext:
        return RequestContext(
            user_id=str(member["user_id"]),
            tenant_id=str(member["tenant_id"]),
            roles=tuple(member["roles"]),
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


async def _render_request(app: FastAPI, format_id: str, document_id: str) -> dict[str, Any]:
    response = await _request(
        app,
        "POST",
        f"{FORMATS}/{format_id}/render",
        json={"entity": CUSTOMER, "document_id": document_id},
    )
    assert response.status_code == 202, response.text
    return response.json()


def _event(tenant_id: UUID, job_id: str) -> WorkerEvent:
    return WorkerEvent(
        event_id=uuid.uuid4(),
        tenant_id=tenant_id,
        event_type="printing.render_requested",
        entity_key="printing.PrintJob",
        document_id=UUID(job_id),
        payload={"job_id": job_id},
    )


async def _run_handler(tenant_id: UUID, job_id: str) -> dict[str, Any]:
    pool = await get_pool()
    async with engine_transaction_for_job(tenant_id=tenant_id, pool=pool) as tx:
        ctx = HandlerContext(tenant_id=tenant_id, event_id=uuid.uuid4(), connection=tx.connection)
        return await render_pdf(_event(tenant_id, job_id), ctx)  # type: ignore[return-value]


async def test_customer_prints_to_pdf_end_to_end(
    tenant: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Acceptance: a CRM Customer prints to PDF end to end (issue #51)."""
    monkeypatch.setenv("PRINTING_PDF_BACKEND", "test-double")
    app = _app_for(tenant)

    created = await _request(
        app, "POST", "/api/v1/resource/crm.Customer", json={"customer_name": "Acme Corp"}
    )
    assert created.status_code == 201, created.text
    customer = created.json()

    made = await _request(
        app, "POST", FORMATS, json={"entity": CUSTOMER, "title": "Standard", "template": TEMPLATE}
    )
    assert made.status_code == 201, made.text
    rendered = await _render_request(app, made.json()["id"], customer["id"])
    assert rendered["status"] == "queued"

    outcome = await _run_handler(tenant["tenant_id"], rendered["job_id"])
    assert outcome["renderer"] == "test-double"
    assert outcome["pdf_size"] > 0

    status = await _request(app, "GET", f"/api/v1/m/printing/jobs/{rendered['job_id']}")
    assert status.status_code == 200, status.text
    done = status.json()
    assert done["status"] == "done"
    assert done["pdf_size"] == outcome["pdf_size"]
    assert done["download_url"] is not None

    # The stored bytes are a real PDF mentioning the customer.
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        key = await admin.fetchval(
            "SELECT pdf_key FROM printing.print_job WHERE id = $1", UUID(rendered["job_id"])
        )
    finally:
        await admin.close()
    from erp_core.storage import get_s3_client, s3_settings_from_env

    settings = s3_settings_from_env()
    stored = get_s3_client(settings).get_object(Bucket=settings.bucket, Key=key)["Body"].read()
    assert stored.startswith(b"%PDF")
    assert b"Acme Corp" in stored
    async with httpx.AsyncClient() as client:
        downloaded = await client.get(done["download_url"])
    assert downloaded.status_code == 200
    assert downloaded.content == stored
    assert "application/pdf" in downloaded.headers.get("content-type", "")
    get_s3_client(settings).delete_object(Bucket=settings.bucket, Key=key)


async def test_redelivery_skips_finished_job(
    tenant: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PRINTING_PDF_BACKEND", "test-double")
    app = _app_for(tenant)
    created = await _request(
        app, "POST", "/api/v1/resource/crm.Customer", json={"customer_name": "Twice Co"}
    )
    customer = created.json()
    made = await _request(
        app, "POST", FORMATS, json={"entity": CUSTOMER, "title": "Standard", "template": TEMPLATE}
    )
    rendered = await _render_request(app, made.json()["id"], customer["id"])
    first = await _run_handler(tenant["tenant_id"], rendered["job_id"])
    assert first["renderer"] == "test-double"
    # A redelivered event for the finished job renders nothing twice.
    assert (await _run_handler(tenant["tenant_id"], rendered["job_id"])) == {
        "skipped": "already_claimed"
    }

    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        key = await admin.fetchval(
            "SELECT pdf_key FROM printing.print_job WHERE id = $1", UUID(rendered["job_id"])
        )
    finally:
        await admin.close()
    from erp_core.storage import get_s3_client, s3_settings_from_env

    settings = s3_settings_from_env()
    get_s3_client(settings).delete_object(Bucket=settings.bucket, Key=key)


async def test_hostile_template_fails_job_with_error(
    tenant: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PRINTING_PDF_BACKEND", "test-double")
    app = _app_for(tenant)
    created = await _request(
        app, "POST", "/api/v1/resource/crm.Customer", json={"customer_name": "Evil Corp"}
    )
    customer = created.json()
    made = await _request(
        app,
        "POST",
        FORMATS,
        json={"entity": CUSTOMER, "title": "Hostile", "template": "{{ ''.__class__.__mro__ }}"},
    )
    rendered = await _render_request(app, made.json()["id"], customer["id"])
    outcome = await _run_handler(tenant["tenant_id"], rendered["job_id"])
    assert outcome["status"] == "failed"
    assert "blocked template" in outcome["error"]
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        row = await admin.fetchrow(
            "SELECT status, error, pdf_key FROM printing.print_job WHERE id = $1",
            UUID(rendered["job_id"]),
        )
        assert row["status"] == "failed"
        assert "TemplateSecurityError" in (row["error"] or "")
        assert row["pdf_key"] is None
    finally:
        await admin.close()


async def test_event_without_job_id_is_rejected(
    tenant: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PRINTING_PDF_BACKEND", "test-double")
    pool = await get_pool()
    async with engine_transaction_for_job(tenant_id=tenant["tenant_id"], pool=pool) as tx:
        ctx = HandlerContext(
            tenant_id=tenant["tenant_id"], event_id=uuid.uuid4(), connection=tx.connection
        )
        bad = WorkerEvent(
            event_id=uuid.uuid4(),
            tenant_id=tenant["tenant_id"],
            event_type="printing.render_requested",
            entity_key="printing.PrintJob",
            document_id=None,
            payload={},
        )
        with pytest.raises(RuntimeError, match="no job_id"):
            await render_pdf(bad, ctx)


async def test_worker_single_pdf_uses_the_company_language(
    tenant: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PRINTING_PDF_BACKEND", "test-double")
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await admin.execute(
            "INSERT INTO core.company (id, tenant_id, name, company_name, country, language)"
            " VALUES ($1, $2, 'COMP-PRT-JOB', 'Acme Kft', 'HU', 'hu')",
            uuid.uuid4(),
            tenant["tenant_id"],
        )
    finally:
        await admin.close()
    app = _app_for(tenant)
    created = await _request(
        app, "POST", "/api/v1/resource/crm.Customer", json={"customer_name": "Hungarian PDF"}
    )
    assert created.status_code == 201, created.text
    made = await _request(
        app,
        "POST",
        FORMATS,
        json={
            "entity": CUSTOMER,
            "title": "Localized",
            "template": (
                '{{ "2026-01-04"|format_date }}|'
                '{{ 301.5|format_currency("HUF") }}|{{ "14:07:00"|format_time }}'
            ),
        },
    )
    assert made.status_code == 201, made.text
    rendered = await _render_request(app, made.json()["id"], created.json()["id"])
    outcome = await _run_handler(tenant["tenant_id"], rendered["job_id"])
    assert outcome["pdf_size"] > 0
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        key = await admin.fetchval(
            "SELECT pdf_key FROM printing.print_job WHERE id = $1", UUID(rendered["job_id"])
        )
    finally:
        await admin.close()
    from erp_core.storage import get_s3_client, s3_settings_from_env

    settings = s3_settings_from_env()
    stored = get_s3_client(settings).get_object(Bucket=settings.bucket, Key=key)["Body"].read()
    assert b"2026. jan. 4." in stored
    assert b"301,50" in stored
    assert b"14:07" in stored
