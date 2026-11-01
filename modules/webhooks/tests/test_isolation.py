"""Isolation suite for the optional webhooks module (issues #55, #222).

Proves tenant isolation for the module's routes on top of the RLS safety
net, mirroring ``apps/api/tests/test_isolation.py`` for the kernel: every
route the module serves (both the stable ``api_prefix`` mount and the
default ``/api/v1/m/webhooks`` mount) is either covered by a scenario in
:data:`ISOLATION_SCENARIOS` or listed in :data:`ISOLATION_ALLOWLIST`, or
:func:`test_every_webhook_route_has_isolation_coverage` fails telling the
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
from cryptography.fernet import Fernet
from erp_api.main import create_app
from erp_api.module_routers import clear_module_enabled_cache
from erp_core.db import close_pool
from erp_core.deps import RequestContext, get_request_context
from erp_core.metadata.compiler import invalidate_all_cached
from erp_webhooks.config import get_webhook_settings
from fastapi import FastAPI

ADMIN_DSN = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
)

pytestmark = pytest.mark.db

#: Route key ("METHOD path") -> isolation scenario test functions that
#: exercise it, for both mounts of the module router. The coverage test
#: fails if a named scenario is missing, so a route can never stay
#: "covered" by a deleted test.
ISOLATION_SCENARIOS: dict[str, tuple[str, ...]] = {
    "POST /api/v1/webhooks/subscriptions": (
        "test_webhook_subscription_cross_tenant_is_404_and_unchanged",
    ),
    "GET /api/v1/webhooks/subscriptions/{subscription_id}/deliveries": (
        "test_webhook_subscription_cross_tenant_is_404_and_unchanged",
    ),
    "POST /api/v1/webhooks/subscriptions/{subscription_id}/test": (
        "test_webhook_subscription_cross_tenant_is_404_and_unchanged",
    ),
    "POST /api/v1/webhooks/subscriptions/{subscription_id}/secret/rotate": (
        "test_webhook_subscription_cross_tenant_is_404_and_unchanged",
    ),
    "POST /api/v1/webhooks/deliveries/{delivery_id}/redeliver": (
        "test_webhook_subscription_cross_tenant_is_404_and_unchanged",
    ),
    "POST /api/v1/m/webhooks/subscriptions": (
        "test_webhook_subscription_cross_tenant_is_404_and_unchanged",
    ),
    "GET /api/v1/m/webhooks/subscriptions/{subscription_id}/deliveries": (
        "test_webhook_subscription_cross_tenant_is_404_and_unchanged",
    ),
    "POST /api/v1/m/webhooks/subscriptions/{subscription_id}/test": (
        "test_webhook_subscription_cross_tenant_is_404_and_unchanged",
    ),
    "POST /api/v1/m/webhooks/subscriptions/{subscription_id}/secret/rotate": (
        "test_webhook_subscription_cross_tenant_is_404_and_unchanged",
    ),
    "POST /api/v1/m/webhooks/deliveries/{delivery_id}/redeliver": (
        "test_webhook_subscription_cross_tenant_is_404_and_unchanged",
    ),
}

#: Route key -> why it carries no tenant data and needs no scenario.
ISOLATION_ALLOWLIST: dict[str, str] = {
    "GET /api/v1/webhooks/event-types": (
        "tenant-independent event-type catalog (standard kinds over the "
        "caller's own installed entities); no stored tenant rows"
    ),
    "GET /api/v1/m/webhooks/event-types": (
        "tenant-independent event-type catalog (standard kinds over the "
        "caller's own installed entities); no stored tenant rows"
    ),
}


def _webhook_module_routes() -> set[str]:
    """Every ``"METHOD path"`` this module serves, from the mounted app."""
    app = create_app()
    return {
        path
        for path in set(getattr(app.state, "module_route_paths", frozenset()))
        if path.split(" ", 1)[1].startswith(("/api/v1/webhooks", "/api/v1/m/webhooks"))
    }


def test_every_webhook_route_has_isolation_coverage() -> None:
    """Every webhook route is covered by a scenario or allowlisted, or this fails."""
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
        _webhook_module_routes() - set(ISOLATION_SCENARIOS) - set(ISOLATION_ALLOWLIST)
    )
    assert not uncovered, (
        f"webhook routes without isolation coverage: {uncovered}; add an isolation "
        "scenario to ISOLATION_SCENARIOS in modules/webhooks/tests/test_isolation.py "
        "(and write it), or a one-line reason to ISOLATION_ALLOWLIST if the route "
        "carries no tenant data"
    )


async def _make_member(admin: asyncpg.Connection, tag: str) -> dict[str, UUID]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    role_id = uuid.uuid4()
    email = f"wh222-{tag}-{user_id.hex}@test.example"
    slug = f"wh222-{tag}-{tenant_id.hex[:12]}"
    await admin.execute(
        "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
        user_id,
        email,
    )
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"WH222 {tag}",
        slug,
    )
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
    )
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
    await admin.execute(
        "INSERT INTO meta.tenant_module (tenant_id, module, state)"
        " VALUES ($1, 'webhooks', 'enabled')",
        tenant_id,
    )
    return {"tenant_id": tenant_id, "user_id": user_id}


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


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
    """Drop the process-wide engine pool after each test (fresh event loop)."""
    yield
    await close_pool()


@pytest_asyncio.fixture
async def seed(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[dict[str, Any]]:
    monkeypatch.setenv("JUSTERP_WEBHOOK_SECRET_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("JUSTERP_WEBHOOK_ALLOW_HTTP", "true")
    monkeypatch.setenv("JUSTERP_WEBHOOK_ALLOW_HOSTS", "127.0.0.1, localhost")
    get_webhook_settings.cache_clear()
    admin = await asyncpg.connect(ADMIN_DSN)
    tenant_a = await _make_member(admin, "a")
    tenant_b = await _make_member(admin, "b")
    clear_module_enabled_cache()
    try:
        yield {"tenant_a": tenant_a, "tenant_b": tenant_b}
    finally:
        try:
            for tenant in (tenant_a, tenant_b):
                await admin.execute(
                    "DELETE FROM webhooks.delivery_log WHERE tenant_id = $1",
                    tenant["tenant_id"],
                )
                await admin.execute(
                    "DELETE FROM webhooks.webhook_secret WHERE tenant_id = $1",
                    tenant["tenant_id"],
                )
                await admin.execute(
                    "DELETE FROM webhooks.webhook_subscription WHERE tenant_id = $1",
                    tenant["tenant_id"],
                )
                await admin.execute(
                    "DELETE FROM events.outbox WHERE tenant_id = $1", tenant["tenant_id"]
                )
                await admin.execute(
                    "DELETE FROM core.naming_counter WHERE tenant_id = $1", tenant["tenant_id"]
                )
                await admin.execute(
                    "DELETE FROM audit.change_log WHERE tenant_id = $1", tenant["tenant_id"]
                )
                await admin.execute(
                    "DELETE FROM core.user_role WHERE tenant_id = $1", tenant["tenant_id"]
                )
                await admin.execute(
                    "DELETE FROM core.role WHERE tenant_id = $1", tenant["tenant_id"]
                )
                await admin.execute(
                    "DELETE FROM meta.tenant_module WHERE tenant_id = $1", tenant["tenant_id"]
                )
                await admin.execute('DELETE FROM core."user" WHERE id = $1', tenant["user_id"])
                await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant["tenant_id"])
            for tenant in (tenant_a, tenant_b):
                await admin.execute("DELETE FROM auth.users WHERE id = $1", tenant["user_id"])
        finally:
            clear_module_enabled_cache()
            invalidate_all_cached()
            await admin.close()


async def _scenario_for_base(seed: dict[str, Any], base: str) -> None:
    """Cross-tenant isolation for one mount of the module router."""
    app_a = _app_for(seed["tenant_a"])
    app_b = _app_for(seed["tenant_b"])

    created = await _request(
        app_a,
        "POST",
        f"{base}/subscriptions",
        json={
            "title": "Iso hook",
            "target_url": "http://127.0.0.1:9/hook",
            "event_types": ["*"],
            "active": True,
        },
    )
    assert created.status_code == 201, created.text
    sub_id = created.json()["id"]
    assert created.json()["secret"]

    foreign = [
        ("GET", f"{base}/subscriptions/{sub_id}/deliveries"),
        ("POST", f"{base}/subscriptions/{sub_id}/test"),
        ("POST", f"{base}/subscriptions/{sub_id}/secret/rotate"),
        ("POST", f"{base}/deliveries/{uuid.uuid4()}/redeliver"),
    ]
    for method, path in foreign:
        response = await _request(app_b, method, path)
        assert response.status_code == 404, (method, path, response.text)

    # Tenant B's own subscription works and starts with an empty log.
    mine = await _request(
        app_b,
        "POST",
        f"{base}/subscriptions",
        json={
            "title": "B hook",
            "target_url": "http://127.0.0.1:9/hook",
            "event_types": ["*"],
            "active": True,
        },
    )
    assert mine.status_code == 201, mine.text
    log_b = await _request(app_b, "GET", f"{base}/subscriptions/{mine.json()['id']}/deliveries")
    assert log_b.status_code == 200, log_b.text
    assert log_b.json()["deliveries"] == []
    assert log_b.json()["secret_configured"] is True

    # Tenant A's subscription and secret are unchanged.
    log_a = await _request(app_a, "GET", f"{base}/subscriptions/{sub_id}/deliveries")
    assert log_a.status_code == 200, log_a.text
    assert log_a.json()["deliveries"] == []
    assert log_a.json()["secret_configured"] is True


async def test_webhook_subscription_cross_tenant_is_404_and_unchanged(
    seed: dict[str, Any],
) -> None:
    """Tenant B can neither see nor touch tenant A's subscriptions or deliveries."""
    await _scenario_for_base(seed, "/api/v1/webhooks")
    await _scenario_for_base(seed, "/api/v1/m/webhooks")
