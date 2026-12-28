"""Tests for the optional webhooks module API (issues #55, #222).

Tenant Admin only: creation with a one-time secret, rotation, test
sends, the delivery log panel feed and redelivery — plus tenant
isolation, generic-path hook validation, and SSRF rejection at the API
boundary. The signed end-to-end (worker against a local HTTP server)
lives in ``test_webhooks_delivery.py``; the cross-tenant isolation
scenarios live in ``test_isolation.py``.
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import asyncpg
import httpx
import pytest
import pytest_asyncio
from cryptography.fernet import Fernet
from erp_core import sdk
from erp_core.db import close_pool, engine_transaction_for_job
from erp_core.deps import RequestContext, get_request_context
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.testing import (
    clear_module_enabled_cache,
    create_app,
    create_identity_user,
    delete_identity_user,
)
from erp_webhooks import delivery, service
from erp_webhooks.config import get_webhook_settings
from fastapi import FastAPI

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")

pytestmark = pytest.mark.db

ENTITY = "webhooks.WebhookSubscription"


async def _make_member(
    admin: asyncpg.Connection, tag: str, *, role: str = "Tenant Admin"
) -> dict[str, UUID]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    role_id = uuid.uuid4()
    email = f"wh55api-{tag}-{user_id.hex}@test.example"
    slug = f"wh55-{tag}-{tenant_id.hex[:12]}"
    await create_identity_user(admin, user_id, email)
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"WH55 API {tag}",
        slug,
    )
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
    )
    await admin.execute(
        "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, $3)",
        role_id,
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


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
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
    tenant_plain = await _make_member(admin, "c", role="Employee")
    for tenant in (tenant_a, tenant_b, tenant_plain):
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state)"
            " VALUES ($1, 'webhooks', 'enabled')",
            tenant["tenant_id"],
        )
    clear_module_enabled_cache()
    try:
        yield {"tenant_a": tenant_a, "tenant_b": tenant_b, "tenant_plain": tenant_plain}
    finally:
        try:
            for tenant in (tenant_a, tenant_b, tenant_plain):
                await admin.execute(
                    "DELETE FROM webhooks.delivery_log WHERE tenant_id = $1", tenant["tenant_id"]
                )
                await admin.execute(
                    "DELETE FROM webhooks.webhook_secret WHERE tenant_id = $1", tenant["tenant_id"]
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
                    "DELETE FROM core.user_role WHERE tenant_id = $1", tenant["tenant_id"]
                )
                await admin.execute(
                    "DELETE FROM core.role WHERE tenant_id = $1", tenant["tenant_id"]
                )
                await admin.execute('DELETE FROM core."user" WHERE id = $1', tenant["user_id"])
                await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant["tenant_id"])
                await admin.execute(
                    "DELETE FROM audit.change_log WHERE tenant_id = $1", tenant["tenant_id"]
                )
            for tenant in (tenant_a, tenant_b, tenant_plain):
                await admin.execute(
                    "DELETE FROM meta.tenant_module WHERE tenant_id = $1", tenant["tenant_id"]
                )
            for tenant in (tenant_a, tenant_b, tenant_plain):
                await delete_identity_user(admin, tenant["user_id"])
        finally:
            invalidate_all_cached()
            await admin.close()


def _ctx_for(
    member: dict[str, UUID], *, roles: tuple[str, ...] = ("Tenant Admin",)
) -> RequestContext:
    return RequestContext(
        user_id=str(member["user_id"]),
        tenant_id=str(member["tenant_id"]),
        roles=roles,
        platform_admin=False,
        principal_type="user",
        scopes=(),
    )


def _app_for(member: dict[str, UUID], *, roles: tuple[str, ...] = ("Tenant Admin",)) -> FastAPI:
    app = create_app()

    def _override() -> RequestContext:
        return _ctx_for(member, roles=roles)

    app.dependency_overrides[get_request_context] = _override
    return app


def _transport_for(member: dict[str, UUID], **kwargs: Any) -> httpx.ASGITransport:
    return httpx.ASGITransport(app=_app_for(member, **kwargs))


async def test_event_types_lists_outbox_reality(seed: dict[str, Any]) -> None:
    transport = httpx.ASGITransport(app=_app_for(seed["tenant_a"]))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/api/v1/webhooks/event-types")
    assert response.status_code == 200, response.text
    event_types = response.json()["event_types"]
    assert "core.Company.created" in event_types
    assert "crm.Customer.deleted" in event_types


async def test_create_returns_secret_once(seed: dict[str, Any]) -> None:
    transport = httpx.ASGITransport(app=_app_for(seed["tenant_a"]))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        created = await client.post(
            "/api/v1/webhooks/subscriptions",
            json={
                "title": "Orders hook",
                "target_url": "http://127.0.0.1:9/hook",
                "event_types": ["crm.Customer.created"],
            },
        )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["secret"]
    assert body["title"] == "Orders hook"
    subscription_id = body["id"]
    # The generic read API never returns secret material.
    transport = httpx.ASGITransport(app=_app_for(seed["tenant_a"]))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        fetched = await client.get(f"/api/v1/resource/{ENTITY}/{subscription_id}")
    assert fetched.status_code == 200, fetched.text
    assert "secret" not in fetched.json()
    assert "secret_cipher" not in fetched.json()


async def test_without_the_servers_key_nothing_is_created_and_both_languages_say_why(
    seed: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("JUSTERP_WEBHOOK_SECRET_KEY")
    get_webhook_settings.cache_clear()
    wanted = {
        "title": "No key",
        "target_url": "http://127.0.0.1:9/hook",
        "event_types": ["crm.Customer.created"],
    }
    async with httpx.AsyncClient(
        transport=_transport_for(seed["tenant_a"]), base_url="http://test"
    ) as client:
        for language, text in (("en", "is not set"), ("hu", "nincs beállítva")):
            refused = await client.post(
                "/api/v1/webhooks/subscriptions",
                json=wanted,
                headers={"Accept-Language": language},
            )
            assert refused.status_code == 503, refused.text
            assert f"JUSTERP_WEBHOOK_SECRET_KEY {text}" in refused.json()["detail"]
        types = await client.get("/api/v1/webhooks/event-types")
        stored = await client.get(f"/api/v1/resource/{ENTITY}")
    assert types.json()["server_key"] == "missing"
    assert stored.status_code == 200, stored.text
    assert "No key" not in stored.text


async def test_after_a_key_change_the_panel_asks_for_a_new_secret(
    seed: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    async with httpx.AsyncClient(
        transport=_transport_for(seed["tenant_a"]), base_url="http://test"
    ) as client:
        created = await client.post(
            "/api/v1/webhooks/subscriptions",
            json={
                "title": "Key change",
                "target_url": "http://127.0.0.1:9/hook",
                "event_types": ["*"],
            },
        )
        path = f"/api/v1/webhooks/subscriptions/{created.json()['id']}"

        async def state() -> tuple[str, bool, bool]:
            body = (await client.get(f"{path}/deliveries")).json()
            return body["server_key"], body["secret_configured"], body["secret_readable"]

        assert await state() == ("set", True, True)
        monkeypatch.setenv("JUSTERP_WEBHOOK_SECRET_KEY", Fernet.generate_key().decode())
        get_webhook_settings.cache_clear()
        assert await state() == ("set", True, False)
        for key, server_key in (("", "missing"), ("too-short", "invalid")):
            monkeypatch.setenv("JUSTERP_WEBHOOK_SECRET_KEY", key)
            get_webhook_settings.cache_clear()
            assert (await state())[0] == server_key
            refused = await client.post(f"{path}/secret/rotate", headers={"Accept-Language": "hu"})
            assert refused.status_code == 503
            assert "nem tud webhookokat aláírni" in refused.json()["detail"]
        monkeypatch.setenv("JUSTERP_WEBHOOK_SECRET_KEY", Fernet.generate_key().decode())
        get_webhook_settings.cache_clear()
        refused = await client.post(f"{path}/test")
        assert refused.status_code == 400
        assert "Rotate the secret" in refused.json()["detail"]
        assert (await client.post(f"{path}/secret/rotate")).status_code == 200
        assert await state() == ("set", True, True)


async def test_create_rejects_ssrf(seed: dict[str, Any]) -> None:
    transport = httpx.ASGITransport(app=_app_for(seed["tenant_a"]))
    bad_urls = [
        "ftp://example.com/hook",
        "https://user:pass@example.com/hook",
        "https://169.254.169.254/latest",
        "https://10.1.2.3/hook",
        "not a url",
    ]
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        for url in bad_urls:
            response = await client.post(
                "/api/v1/webhooks/subscriptions",
                json={"title": "bad", "target_url": url, "event_types": ["*"]},
            )
            assert response.status_code == 400, (url, response.text)


async def test_create_rejects_bad_event_types(seed: dict[str, Any]) -> None:
    transport = httpx.ASGITransport(app=_app_for(seed["tenant_a"]))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/api/v1/webhooks/subscriptions",
            json={
                "title": "bad",
                "target_url": "http://127.0.0.1:9/hook",
                "event_types": ["nope"],
            },
        )
    assert response.status_code == 400, response.text


async def test_generic_create_validates_url(seed: dict[str, Any]) -> None:
    """The engine hook enforces the same policy on the generic path."""
    transport = httpx.ASGITransport(app=_app_for(seed["tenant_a"]))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            f"/api/v1/resource/{ENTITY}",
            json={
                "title": "generic",
                "target_url": "https://10.1.2.3/hook",
                "event_types": ["*"],
            },
        )
    assert response.status_code == 400, response.text


async def test_rotate_test_and_redeliver_flow(seed: dict[str, Any]) -> None:
    member = seed["tenant_a"]
    transport = httpx.ASGITransport(app=_app_for(member))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        created = await client.post(
            "/api/v1/webhooks/subscriptions",
            json={
                "title": "flow",
                "target_url": "http://127.0.0.1:9/hook",
                "event_types": ["crm.Customer.created"],
            },
        )
        assert created.status_code == 201, created.text
        subscription_id = created.json()["id"]
        first_secret = created.json()["secret"]
        rotated = await client.post(
            f"/api/v1/webhooks/subscriptions/{subscription_id}/secret/rotate"
        )
        assert rotated.status_code == 200, rotated.text
        assert rotated.json()["secret"]
        assert rotated.json()["secret"] != first_secret
        tested = await client.post(f"/api/v1/webhooks/subscriptions/{subscription_id}/test")
        assert tested.status_code == 202, tested.text
        delivery_id = tested.json()["delivery_id"]
        log = await client.get(f"/api/v1/webhooks/subscriptions/{subscription_id}/deliveries")
        assert log.status_code == 200, log.text
        assert log.json()["secret_configured"] is True
        entries = log.json()["deliveries"]
        assert len(entries) == 1
        assert entries[0]["delivery_id"] == delivery_id
        assert entries[0]["event_type"] == "webhooks.test"
        assert entries[0]["status"] == "pending"
        redelivered = await client.post(f"/api/v1/webhooks/deliveries/{delivery_id}/redeliver")
        assert redelivered.status_code == 202, redelivered.text
        assert redelivered.json()["status"] == "pending"


async def test_the_test_event_arrives_with_its_message(
    seed: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[dict[str, Any]] = []

    def receive(target: Any, body: bytes, *args: Any, **kwargs: Any) -> tuple[int, bytes]:
        sent.append(json.loads(body))
        return 200, b""

    monkeypatch.setattr(delivery, "deliver_checked", receive)
    tenant_id = seed["tenant_a"]["tenant_id"]
    transport = _transport_for(seed["tenant_a"])
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        created = await client.post(
            "/api/v1/webhooks/subscriptions",
            json={"title": "t", "target_url": "http://127.0.0.1:9/hook", "event_types": ["*"]},
        )
        assert created.status_code == 201, created.text
        tested = await client.post(f"/api/v1/webhooks/subscriptions/{created.json()['id']}/test")
        assert tested.status_code == 202, tested.text
        delivery_id = tested.json()["delivery_id"]
        async with engine_transaction_for_job(tenant_id=tenant_id) as tx:
            await delivery.deliver(
                SimpleNamespace(connection=tx.connection, tenant_id=tenant_id), delivery_id
            )
    assert [(body["event_type"], body["payload"]) for body in sent] == [
        ("webhooks.test", {"message": "test delivery from the subscription form"})
    ]


async def test_a_delivery_without_its_content_is_refused_with_the_reason(
    seed: dict[str, Any],
) -> None:
    tenant_id = seed["tenant_a"]["tenant_id"]
    transport = _transport_for(seed["tenant_a"])
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        created = await client.post(
            "/api/v1/webhooks/subscriptions",
            json={"title": "t", "target_url": "http://127.0.0.1:9/hook", "event_types": ["*"]},
        )
        assert created.status_code == 201, created.text
        record, delivery_id = uuid.uuid4(), uuid.uuid4()
        async with engine_transaction_for_job(tenant_id=tenant_id) as tx:
            await service.create_delivery(
                tx.connection,
                tenant_id=tenant_id,
                subscription_id=UUID(created.json()["id"]),
                event_id=uuid.uuid4(),
                event_type="crm.Customer.created",
                delivery_id=delivery_id,
                records=[sdk.record_name("crm.Customer", record)],
            )
            await sdk.forget_copies(
                tx.connection, tenant_id=tenant_id, records={"crm.Customer": [record]}
            )
        refused = await client.post(f"/api/v1/webhooks/deliveries/{delivery_id}/redeliver")
    assert refused.status_code == 409, refused.text
    assert refused.json()["details"]["reason"] == "content_gone"


async def test_test_requires_secret(seed: dict[str, Any]) -> None:
    """Generic-path subscriptions have no secret until rotation."""
    member = seed["tenant_a"]
    transport = httpx.ASGITransport(app=_app_for(member))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        created = await client.post(
            f"/api/v1/resource/{ENTITY}",
            json={
                "title": "nosecret",
                "target_url": "http://127.0.0.1:9/hook",
                "event_types": ["*"],
            },
        )
        assert created.status_code == 201, created.text
        subscription_id = created.json()["id"]
        tested = await client.post(f"/api/v1/webhooks/subscriptions/{subscription_id}/test")
        assert tested.status_code == 400, tested.text


async def test_tenant_isolation(seed: dict[str, Any]) -> None:
    member_a, member_b = seed["tenant_a"], seed["tenant_b"]
    transport_a = httpx.ASGITransport(app=_app_for(member_a))
    async with httpx.AsyncClient(transport=transport_a, base_url="http://test") as client_a:
        created = await client_a.post(
            "/api/v1/webhooks/subscriptions",
            json={
                "title": "private",
                "target_url": "http://127.0.0.1:9/hook",
                "event_types": ["*"],
            },
        )
        assert created.status_code == 201, created.text
        subscription_id = created.json()["id"]
    transport_b = httpx.ASGITransport(app=_app_for(member_b))
    async with httpx.AsyncClient(transport=transport_b, base_url="http://test") as client_b:
        for method, path in [
            ("get", f"/api/v1/webhooks/subscriptions/{subscription_id}/deliveries"),
            ("post", f"/api/v1/webhooks/subscriptions/{subscription_id}/secret/rotate"),
            ("post", f"/api/v1/webhooks/subscriptions/{subscription_id}/test"),
        ]:
            response = await client_b.request(method, path)
            assert response.status_code == 404, (method, path, response.text)


async def test_non_admin_forbidden(seed: dict[str, Any]) -> None:
    member = seed["tenant_plain"]
    app = _app_for(member, roles=("Employee",))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        assert (await client.get("/api/v1/webhooks/event-types")).status_code == 403
        response = await client.post(
            "/api/v1/webhooks/subscriptions",
            json={"title": "x", "target_url": "http://127.0.0.1:9/h", "event_types": ["*"]},
        )
        assert response.status_code == 403


async def test_disable_stops_pending_deliveries(seed: dict[str, Any]) -> None:
    member = seed["tenant_a"]
    transport = httpx.ASGITransport(app=_app_for(member))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        created = await client.post(
            "/api/v1/webhooks/subscriptions",
            json={
                "title": "doomed",
                "target_url": "http://127.0.0.1:9/hook",
                "event_types": ["*"],
            },
        )
        assert created.status_code == 201, created.text
        subscription_id = created.json()["id"]
        tested = await client.post(f"/api/v1/webhooks/subscriptions/{subscription_id}/test")
        assert tested.status_code == 202, tested.text
        current = await client.get(f"/api/v1/resource/{ENTITY}/{subscription_id}")
        assert current.status_code == 200, current.text
        patched = await client.patch(
            f"/api/v1/resource/{ENTITY}/{subscription_id}",
            json={"active": False, "version": current.json()["version"]},
        )
        assert patched.status_code == 200, patched.text
        log = await client.get(f"/api/v1/webhooks/subscriptions/{subscription_id}/deliveries")
        assert log.status_code == 200, log.text
        assert log.json()["deliveries"][0]["status"] == "dead"
