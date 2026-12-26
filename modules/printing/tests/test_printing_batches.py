"""Batch printing (issue #91, slice 1).

Many documents into one PDF, or one PDF per document as a ZIP, as a
worker job with progress and a notification-style status (job state
endpoint + UI toast; ``notifications.send`` only via ``ctx.features``
with ``fallback="skip"``). Acceptance: 500 documents run as a job and
never block the API (stubbed renderer; 202 quickly, worker chunks with
bounded memory). Field levels apply in batches too.
"""

from __future__ import annotations

import io
import itertools
import os
import time
import uuid
import zipfile
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import asyncpg
import httpx
import pytest
import pytest_asyncio
from erp_core.db import close_pool, engine_transaction_for_job, get_pool
from erp_core.deps import RequestContext, get_request_context
from erp_core.events import WorkerEvent
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.modules.features import invalidate_feature_cache
from erp_core.testing import (
    clear_module_enabled_cache,
    create_app,
    create_identity_user,
    delete_identity_user,
)
from erp_printing.batches import BATCH_CHUNK_SIZE
from erp_printing.jobs import _notify_batch_done, render_batch
from erp_worker.runner import HandlerContext
from fastapi import FastAPI

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")

pytestmark = pytest.mark.db

CUSTOMER = "crm.Customer"
FORMATS = "/api/v1/m/printing/formats"
BATCHES = "/api/v1/m/printing/batches/render"
LIST_RENDER = "/api/v1/m/printing/lists/render"
TEMPLATE = "<h1>{{ doc.customer_name }}</h1><p>phone={{ doc.phone|default('') }}</p>"


async def _make_member(admin: asyncpg.Connection, tag: str) -> dict[str, Any]:
    tenant_id = uuid.uuid4()
    users: dict[str, UUID] = {}
    for label, _role in (("admin", "Tenant Admin"), ("manager", "Sales Manager")):
        user_id = uuid.uuid4()
        await create_identity_user(
            admin, user_id, f"pbatch-{tag}-{label}-{user_id.hex}@test.example"
        )
        users[label] = user_id
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Print Batch {tag}",
        f"pbatch-{tag}-{tenant_id.hex[:12]}",
    )
    for user_id in users.values():
        await admin.execute(
            'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
        )
    for _label, role in (("admin", "Tenant Admin"), ("manager", "Sales Manager")):
        await admin.execute(
            "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, $3)",
            uuid.uuid4(),
            tenant_id,
            role,
        )
        role_id = await admin.fetchval(
            "SELECT id FROM core.role WHERE tenant_id = $1 AND name = $2", tenant_id, role
        )
        holder = users["admin" if role == "Tenant Admin" else "manager"]
        await admin.execute(
            "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
            tenant_id,
            holder,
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
    created = await _make_member(admin, "a")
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
            for user_id in created["users"].values():
                await admin.execute('DELETE FROM core."user" WHERE id = $1', user_id)
            await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
            for user_id in created["users"].values():
                await delete_identity_user(admin, user_id)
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


async def _seed_format(app: FastAPI) -> dict[str, Any]:
    response = await _request(
        app, "POST", FORMATS, json={"entity": CUSTOMER, "title": "Batch", "template": TEMPLATE}
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _run_batch(tenant_id: UUID, batch_id: str) -> dict[str, Any]:
    pool = await get_pool()
    async with engine_transaction_for_job(tenant_id=tenant_id, pool=pool) as tx:
        ctx = HandlerContext(tenant_id=tenant_id, event_id=uuid.uuid4(), connection=tx.connection)
        event = WorkerEvent(
            event_id=uuid.uuid4(),
            tenant_id=tenant_id,
            event_type="printing.batch_requested",
            entity_key="printing.PrintBatch",
            document_id=UUID(batch_id),
            payload={"batch_id": batch_id},
        )
        return await render_batch(event, ctx)  # type: ignore[return-value]


async def _seed_customers_api(app: FastAPI, count: int) -> list[str]:
    ids: list[str] = []
    for index in range(count):
        created = await _request(
            app,
            "POST",
            "/api/v1/resource/crm.Customer",
            json={"customer_name": f"Batch Co {index:03d}"},
        )
        assert created.status_code == 201, created.text
        ids.append(created.json()["id"])
    return ids


async def test_batch_combined_renders_one_pdf(
    tenant: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PRINTING_PDF_BACKEND", "test-double")
    admin_app = _app_for(tenant, "admin", ("Tenant Admin",))
    await _seed_format(admin_app)
    ids = await _seed_customers_api(admin_app, 3)
    queued = await _request(
        admin_app,
        "POST",
        BATCHES,
        json={"entity": CUSTOMER, "document_ids": ids, "mode": "combined"},
    )
    assert queued.status_code == 202, queued.text
    body = queued.json()
    assert body["total"] == 3
    assert body["done"] == 0
    outcome = await _run_batch(tenant["tenant_id"], body["batch_id"])
    assert outcome["pdf_size"] > 0
    status = (
        await _request(admin_app, "GET", f"/api/v1/m/printing/batches/{body['batch_id']}")
    ).json()
    assert status["status"] == "done"
    assert status["result_mime"] == "application/pdf"
    assert status["download_url"] is not None
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        key = await admin.fetchval(
            "SELECT result_key FROM printing.print_batch WHERE id = $1", UUID(body["batch_id"])
        )
    finally:
        await admin.close()
    from erp_core.storage import get_s3_client, s3_settings_from_env

    settings = s3_settings_from_env()
    stored = get_s3_client(settings).get_object(Bucket=settings.bucket, Key=key)["Body"].read()
    assert stored.startswith(b"%PDF")
    assert b"Batch Co 000" in stored
    assert b"Batch Co 002" in stored
    get_s3_client(settings).delete_object(Bucket=settings.bucket, Key=key)


async def test_batch_zip_packs_one_pdf_per_document(
    tenant: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PRINTING_PDF_BACKEND", "test-double")
    admin_app = _app_for(tenant, "admin", ("Tenant Admin",))
    await _seed_format(admin_app)
    ids = await _seed_customers_api(admin_app, 3)
    queued = await _request(
        admin_app, "POST", BATCHES, json={"entity": CUSTOMER, "document_ids": ids, "mode": "zip"}
    )
    assert queued.status_code == 202, queued.text
    outcome = await _run_batch(tenant["tenant_id"], queued.json()["batch_id"])
    assert outcome["result_size"] > 0
    status = (
        await _request(admin_app, "GET", f"/api/v1/m/printing/batches/{queued.json()['batch_id']}")
    ).json()
    assert status["result_mime"] == "application/zip"
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        key = await admin.fetchval(
            "SELECT result_key FROM printing.print_batch WHERE id = $1",
            UUID(queued.json()["batch_id"]),
        )
    finally:
        await admin.close()
    from erp_core.storage import get_s3_client, s3_settings_from_env

    settings = s3_settings_from_env()
    stored = get_s3_client(settings).get_object(Bucket=settings.bucket, Key=key)["Body"].read()
    assert stored.startswith(b"PK")
    archive = zipfile.ZipFile(io.BytesIO(stored))
    assert len(archive.namelist()) == 3
    first = archive.read(archive.namelist()[0])
    assert first.startswith(b"%PDF")
    get_s3_client(settings).delete_object(Bucket=settings.bucket, Key=key)


async def test_batch_rejects_beyond_max(tenant: dict[str, Any]) -> None:
    admin_app = _app_for(tenant, "admin", ("Tenant Admin",))
    await _seed_format(admin_app)
    refused = await _request(
        admin_app,
        "POST",
        BATCHES,
        json={
            "entity": CUSTOMER,
            "document_ids": [str(uuid.uuid4()) for _ in range(501)],
            "mode": "combined",
        },
    )
    assert refused.status_code == 400, refused.text
    assert "500" in refused.text
    assert "split" in refused.text


async def test_batch_hides_restricted_fields(tenant: dict[str, Any]) -> None:
    admin_app = _app_for(tenant, "admin", ("Tenant Admin",))
    await _seed_format(admin_app)
    seed = await _request(
        admin_app,
        "POST",
        "/api/v1/resource/crm.Customer",
        json={"customer_name": "Batch Secret", "phone": "555-BATCH-SECRET"},
    )
    assert seed.status_code == 201, seed.text
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await admin.execute(
            "UPDATE meta.field SET permlevel = 1"
            " WHERE entity_key = 'crm.Customer' AND fieldname = 'phone'"
        )
        await admin.execute(
            "INSERT INTO meta.permission"
            " (entity_key, role, permlevel, module, can_read, can_print)"
            " VALUES ('crm.Customer', 'Tenant Admin', 1, 'crm-batch-test', TRUE, TRUE)"
            " ON CONFLICT DO NOTHING"
        )
        invalidate_all_cached()
        manager_app = _app_for(tenant, "manager", ("Sales Manager",))
        queued = await _request(
            manager_app,
            "POST",
            BATCHES,
            json={"entity": CUSTOMER, "document_ids": [seed.json()["id"]], "mode": "combined"},
        )
        assert queued.status_code == 202, queued.text
        admin_db = await asyncpg.connect(ADMIN_DSN)
        try:
            row = await admin_db.fetchrow(
                "SELECT document_snapshots FROM printing.print_batch WHERE id = $1",
                UUID(queued.json()["batch_id"]),
            )
            import json as _json

            snapshots = _json.loads(row["document_snapshots"])
            assert len(snapshots) == 1
            assert "555-BATCH-SECRET" not in _json.dumps(snapshots)
        finally:
            await admin_db.close()
    finally:
        await admin.execute(
            "UPDATE meta.field SET permlevel = 0"
            " WHERE entity_key = 'crm.Customer' AND fieldname = 'phone'"
        )
        await admin.execute("DELETE FROM meta.permission WHERE module = 'crm-batch-test'")
        invalidate_all_cached()
        await admin.close()


async def test_batch_500_runs_as_job_without_blocking(
    tenant: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Acceptance: 500 documents return 202 quickly; the worker chunks them."""
    monkeypatch.setenv("PRINTING_PDF_BACKEND", "test-double")
    admin_app = _app_for(tenant, "admin", ("Tenant Admin",))
    await _seed_format(admin_app)
    # Bulk-seed 500 rows in one statement (fast, tenant-scoped).
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await admin.executemany(
            "INSERT INTO crm.customer (tenant_id, name, customer_name, status)"
            " VALUES ($1, $2, $3, 'Active')",
            [
                (tenant["tenant_id"], f"BULK-{index:04d}", f"Bulk Co {index:04d}")
                for index in range(500)
            ],
        )
        ids = [
            str(row["id"])
            for row in await admin.fetch(
                "SELECT id FROM crm.customer WHERE tenant_id = $1 ORDER BY name",
                tenant["tenant_id"],
            )
        ]
    finally:
        await admin.close()
    assert len(ids) == 500
    started = time.monotonic()
    queued = await _request(
        admin_app,
        "POST",
        BATCHES,
        json={"entity": CUSTOMER, "document_ids": ids, "mode": "combined"},
    )
    elapsed = time.monotonic() - started
    assert queued.status_code == 202, queued.text
    assert elapsed < 60, f"batch queue blocked the API for {elapsed:.1f}s"
    body = queued.json()
    assert body["total"] == 500
    # The worker advances in bounded chunks (progress is observable).
    progress_updates: list[int] = []
    from erp_printing import batches as _batches

    real_update = _batches.update_batch_progress

    async def _spy(connection: Any, *, batch_id: UUID, tenant_id: UUID, done_count: int) -> None:
        progress_updates.append(done_count)
        await real_update(connection, batch_id=batch_id, tenant_id=tenant_id, done_count=done_count)

    monkeypatch.setattr(_batches, "update_batch_progress", _spy)
    # The jobs module imported the name directly: patch it there too.
    import erp_printing.jobs as _jobs

    monkeypatch.setattr(_jobs, "update_batch_progress", _spy)
    outcome = await _run_batch(tenant["tenant_id"], body["batch_id"])
    assert outcome["pdf_size"] > 0
    assert len(progress_updates) >= 500 // BATCH_CHUNK_SIZE
    assert sorted(progress_updates) == progress_updates
    status = (
        await _request(admin_app, "GET", f"/api/v1/m/printing/batches/{body['batch_id']}")
    ).json()
    assert status["status"] == "done"
    assert status["done"] == 500
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        key = await admin.fetchval(
            "SELECT result_key FROM printing.print_batch WHERE id = $1", UUID(body["batch_id"])
        )
    finally:
        await admin.close()
    from erp_core.storage import get_s3_client, s3_settings_from_env

    settings = s3_settings_from_env()
    get_s3_client(settings).delete_object(Bucket=settings.bucket, Key=key)


async def test_worker_batch_pdf_localizes_body_and_first_page_header(
    tenant: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PRINTING_PDF_BACKEND", "test-double")
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await admin.execute(
            "INSERT INTO core.company (id, tenant_id, name, company_name, country, language)"
            " VALUES ($1, $2, 'COMP-PRT-BATCH', 'Acme Kft', 'HU', 'hu')",
            uuid.uuid4(),
            tenant["tenant_id"],
        )
    finally:
        await admin.close()
    admin_app = _app_for(tenant, "admin", ("Tenant Admin",))
    made = await _request(
        admin_app,
        "POST",
        FORMATS,
        json={
            "entity": CUSTOMER,
            "title": "Localized batch",
            "template": '{{ "2026-01-04"|format_date }}|{{ 301.5|format_currency("HUF") }}',
            "header_html": '{{ "2026-02-05"|format_date }}',
        },
    )
    assert made.status_code == 201, made.text
    ids = await _seed_customers_api(admin_app, 1)
    queued = await _request(
        admin_app,
        "POST",
        BATCHES,
        json={"entity": CUSTOMER, "document_ids": ids, "mode": "combined"},
    )
    assert queued.status_code == 202, queued.text
    body = queued.json()
    outcome = await _run_batch(tenant["tenant_id"], body["batch_id"])
    assert outcome["pdf_size"] > 0
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        key = await admin.fetchval(
            "SELECT result_key FROM printing.print_batch WHERE id = $1", UUID(body["batch_id"])
        )
    finally:
        await admin.close()
    from erp_core.storage import get_s3_client, s3_settings_from_env

    settings = s3_settings_from_env()
    stored = get_s3_client(settings).get_object(Bucket=settings.bucket, Key=key)["Body"].read()
    assert b"2026. jan. 4." in stored
    assert b"301,50" in stored
    assert b"2026. febr. 5." in stored


async def test_a_failing_batch_notification_does_not_abort_the_job() -> None:
    """The finished batch still commits when the notification's query failed (issue #418)."""

    class _FailingNotifications:
        async def call(self, _feature: str, connection: Any, **_: Any) -> None:
            await connection.fetchval("SELECT 1 / 0")

    connection = await asyncpg.connect(ADMIN_DSN)
    claimed = SimpleNamespace(
        id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        requested_by=uuid.uuid4(),
        entity_key="crm.Customer",
        mode="zip",
    )
    try:
        async with connection.transaction():
            ctx = SimpleNamespace(connection=connection, features=_FailingNotifications())
            await _notify_batch_done(ctx, claimed, ok=True, message="done")
            assert await connection.fetchval("SELECT 1") == 1
    finally:
        await connection.close()


async def test_print_names_stay_unique_when_ids_start_alike(
    tenant: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Job, batch and log names keep the whole random id, not its start (#425)."""
    numbers = itertools.count(1)
    base = uuid.uuid4().int >> 48 << 48

    def _alike() -> UUID:
        return UUID(int=base + next(numbers))

    monkeypatch.setattr("erp_printing.api.uuid", SimpleNamespace(uuid4=_alike))
    app = _app_for(tenant, "admin", ("Tenant Admin",))
    format_id = (await _seed_format(app))["id"]
    # Customers made together have ids that start alike too.
    documents = await _seed_customers_api(app, 2)

    for document_id in documents:
        job = await _request(
            app,
            "POST",
            f"{FORMATS}/{format_id}/render",
            json={"entity": CUSTOMER, "document_id": document_id},
        )
        assert job.status_code == 202, job.text
    for _ in range(2):
        batch = await _request(
            app, "POST", BATCHES, json={"entity": CUSTOMER, "document_ids": documents}
        )
        assert batch.status_code == 202, batch.text
        listed = await _request(app, "POST", LIST_RENDER, json={"entity": CUSTOMER})
        assert listed.status_code == 202, listed.text
