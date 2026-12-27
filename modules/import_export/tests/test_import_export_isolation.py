"""Isolation suite for the optional import_export module (issues #52, #223).

Proves tenant isolation for the module's routes (the engine scopes every
statement to the request tenant, issue #343), mirroring
``apps/api/tests/test_isolation.py`` for the kernel: every
route the module serves (both the stable ``api_prefix`` mount and the
default ``/api/v1/m/import_export`` mount) is either covered by a scenario
in :data:`ISOLATION_SCENARIOS` or listed in :data:`ISOLATION_ALLOWLIST`, or
:func:`test_every_transfer_route_has_isolation_coverage` fails telling the
next developer to add a scenario.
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
from erp_core.db import close_pool
from erp_core.deps import RequestContext, get_request_context
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.testing import (
    clear_module_enabled_cache,
    create_app,
    create_identity_user,
    delete_identity_user,
)
from fastapi import FastAPI
from scratch import drop_widget, ensure_widget

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")

pytestmark = pytest.mark.db

WIDGET = "t99.Widget"

#: Route key ("METHOD path") -> isolation scenario test functions that
#: exercise it, for both mounts of the module router. The coverage test
#: fails if a named scenario is missing, so a route can never stay
#: "covered" by a deleted test.
ISOLATION_SCENARIOS: dict[str, tuple[str, ...]] = {
    "POST /api/v1/import_export/import/{entity}": ("test_transfer_jobs_are_tenant_scoped",),
    "POST /api/v1/import_export/import/{entity}/{job_id}/preview": (
        "test_transfer_jobs_are_tenant_scoped",
    ),
    "POST /api/v1/import_export/import/{entity}/{job_id}/run": (
        "test_transfer_jobs_are_tenant_scoped",
    ),
    "GET /api/v1/import_export/import/{entity}/{job_id}": ("test_transfer_jobs_are_tenant_scoped",),
    "GET /api/v1/import_export/import/{entity}/{job_id}/errors": (
        "test_transfer_jobs_are_tenant_scoped",
    ),
    "POST /api/v1/import_export/export/{entity}": ("test_transfer_jobs_are_tenant_scoped",),
    "GET /api/v1/import_export/export/{entity}/{job_id}": ("test_transfer_jobs_are_tenant_scoped",),
    "GET /api/v1/import_export/export/{entity}/{job_id}/download": (
        "test_transfer_jobs_are_tenant_scoped",
    ),
    "POST /api/v1/m/import_export/import/{entity}": ("test_transfer_jobs_are_tenant_scoped",),
    "POST /api/v1/m/import_export/import/{entity}/{job_id}/preview": (
        "test_transfer_jobs_are_tenant_scoped",
    ),
    "POST /api/v1/m/import_export/import/{entity}/{job_id}/run": (
        "test_transfer_jobs_are_tenant_scoped",
    ),
    "GET /api/v1/m/import_export/import/{entity}/{job_id}": (
        "test_transfer_jobs_are_tenant_scoped",
    ),
    "GET /api/v1/m/import_export/import/{entity}/{job_id}/errors": (
        "test_transfer_jobs_are_tenant_scoped",
    ),
    "POST /api/v1/m/import_export/export/{entity}": ("test_transfer_jobs_are_tenant_scoped",),
    "GET /api/v1/m/import_export/export/{entity}/{job_id}": (
        "test_transfer_jobs_are_tenant_scoped",
    ),
    "GET /api/v1/m/import_export/export/{entity}/{job_id}/download": (
        "test_transfer_jobs_are_tenant_scoped",
    ),
}

#: Route key -> why it carries no tenant data and needs no scenario.
ISOLATION_ALLOWLIST: dict[str, str] = {}


def _transfer_module_routes() -> set[str]:
    """Every ``"METHOD path"`` this module serves, from the mounted app."""
    app = create_app()
    return {
        path
        for path in set(getattr(app.state, "module_route_paths", frozenset()))
        if path.split(" ", 1)[1].startswith(("/api/v1/import_export", "/api/v1/m/import_export"))
    }


def test_every_transfer_route_has_isolation_coverage() -> None:
    """Every transfer route is covered by a scenario or allowlisted, or this fails."""
    missing = [
        name
        for names in ISOLATION_SCENARIOS.values()
        for name in names
        if not (name.startswith("test_") and callable(globals().get(name)))
    ]
    assert not missing, (
        f"ISOLATION_SCENARIOS names missing test functions: {missing}; "
        "a route can never stay covered by a deleted test"
    )
    uncovered = sorted(
        _transfer_module_routes() - set(ISOLATION_SCENARIOS) - set(ISOLATION_ALLOWLIST)
    )
    assert not uncovered, (
        "transfer routes without isolation coverage: "
        f"{uncovered}; add an isolation scenario to ISOLATION_SCENARIOS in "
        "modules/import_export/tests/test_import_export_isolation.py (and write it), "
        "or a one-line reason to ISOLATION_ALLOWLIST if the route carries no tenant data"
    )


async def _make_member(admin: asyncpg.Connection, tag: str) -> dict[str, UUID]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    email = f"ie223-{tag}-{user_id.hex}@test.example"
    slug = f"ie223-{tag}-{tenant_id.hex[:12]}"
    await create_identity_user(admin, user_id, email)
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"IE223 {tag}",
        slug,
    )
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
    )
    role_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, 'Tenant Admin')",
        role_id,
        tenant_id,
    )
    await admin.execute(
        "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
        tenant_id,
        user_id,
        role_id,
    )
    return {"tenant_id": tenant_id, "user_id": user_id}


@pytest_asyncio.fixture
async def seed() -> AsyncIterator[dict[str, Any]]:
    admin = await asyncpg.connect(ADMIN_DSN)
    await ensure_widget(admin)
    tenant_a = await _make_member(admin, "a")
    tenant_b = await _make_member(admin, "b")
    for tenant in (tenant_a, tenant_b):
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state)"
            " VALUES ($1, 'import_export', 'enabled')",
            tenant["tenant_id"],
        )
    clear_module_enabled_cache()
    try:
        yield {"tenant_a": tenant_a, "tenant_b": tenant_b}
    finally:
        try:
            for tenant in (tenant_a, tenant_b):
                await admin.execute(
                    "DELETE FROM import_export.transfer_job WHERE tenant_id = $1",
                    tenant["tenant_id"],
                )
                await admin.execute(
                    "DELETE FROM t99.widget WHERE tenant_id = $1", tenant["tenant_id"]
                )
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
                    "DELETE FROM meta.tenant_module WHERE tenant_id = $1", tenant["tenant_id"]
                )
                await admin.execute(
                    "DELETE FROM core.user_role WHERE tenant_id = $1", tenant["tenant_id"]
                )
                await admin.execute(
                    "DELETE FROM core.role WHERE tenant_id = $1", tenant["tenant_id"]
                )
                await admin.execute('DELETE FROM core."user" WHERE id = $1', tenant["user_id"])
                await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant["tenant_id"])
                await delete_identity_user(admin, tenant["user_id"])
        finally:
            await drop_widget(admin)
            invalidate_all_cached()
            await admin.close()


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
    yield
    await close_pool()


def _ctx_for(member: dict[str, UUID]) -> RequestContext:
    return RequestContext(
        user_id=str(member["user_id"]),
        tenant_id=str(member["tenant_id"]),
        roles=("Tenant Admin",),
        platform_admin=False,
        principal_type="user",
        scopes=(),
    )


def _app_for(member: dict[str, UUID]) -> FastAPI:
    app = create_app()

    def _override() -> RequestContext:
        return _ctx_for(member)

    app.dependency_overrides[get_request_context] = _override
    return app


async def _request(app: FastAPI, method: str, path: str, **kwargs: Any) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.request(method, path, **kwargs)


@pytest.mark.parametrize("prefix", ["/api/v1/import_export", "/api/v1/m/import_export"])
async def test_transfer_jobs_are_tenant_scoped(seed: dict[str, Any], prefix: str) -> None:
    """Import/export jobs never cross tenants: 404 on foreign jobs, own rows only."""
    entity = WIDGET
    app_a = _app_for(seed["tenant_a"])
    app_b = _app_for(seed["tenant_b"])
    marker = "widget_name"

    async def _upload_and_run(app: FastAPI, tag: str) -> str:
        body = f"{marker}\nIso {tag}\n"
        upload = await _request(
            app,
            "POST",
            f"{prefix}/import/{entity}",
            files={"file": ("w.csv", body.encode(), "text/csv")},
        )
        assert upload.status_code == 201, upload.text
        job_id = upload.json()["job"]["id"]
        run = await _request(
            app,
            "POST",
            f"{prefix}/import/{entity}/{job_id}/run",
            json={"column_mapping": {marker: marker}},
        )
        assert run.status_code == 200, run.text
        assert run.json()["summary"]["created"] == 1
        return str(job_id)

    job_a = await _upload_and_run(app_a, f"A-{prefix}")
    job_b = await _upload_and_run(app_b, f"B-{prefix}")

    denied = await _request(app_b, "GET", f"{prefix}/import/{entity}/{job_a}")
    assert denied.status_code == 404, denied.text
    denied = await _request(app_b, "GET", f"{prefix}/import/{entity}/{job_a}/errors")
    assert denied.status_code == 404, denied.text
    for step in ("preview", "run"):
        denied = await _request(
            app_b,
            "POST",
            f"{prefix}/import/{entity}/{job_a}/{step}",
            json={"column_mapping": {marker: marker}},
        )
        assert denied.status_code == 404, denied.text
    own_status = await _request(app_b, "GET", f"{prefix}/import/{entity}/{job_b}")
    assert own_status.status_code == 200

    started_a = await _request(app_a, "POST", f"{prefix}/export/{entity}", json={"format": "csv"})
    assert started_a.status_code == 201, started_a.text
    export_a = str(started_a.json()["job_id"])
    started_b = await _request(app_b, "POST", f"{prefix}/export/{entity}", json={"format": "csv"})
    assert started_b.status_code == 201, started_b.text
    export_b = str(started_b.json()["job_id"])

    foreign_status = await _request(app_b, "GET", f"{prefix}/export/{entity}/{export_a}")
    assert foreign_status.status_code == 404
    foreign_file = await _request(app_b, "GET", f"{prefix}/export/{entity}/{export_a}/download")
    assert foreign_file.status_code == 404

    download_a = await _request(app_a, "GET", f"{prefix}/export/{entity}/{export_a}/download")
    assert download_a.status_code == 200, download_a.text
    download_b = await _request(app_b, "GET", f"{prefix}/export/{entity}/{export_b}/download")
    assert download_b.status_code == 200, download_b.text
