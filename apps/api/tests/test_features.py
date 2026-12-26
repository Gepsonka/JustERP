"""Feature availability endpoint and degradation report (``ARCHITECTURE.md`` §9.12).

Neutral scratch modules (never a business module): ``courier`` provides
``post.send`` (with a ``send`` callable) and ``post.tracking``;
``shop`` uses ``post.send`` with ``skip``; ``ledger`` uses it with
``error``. The suite runs the same tenant with the provider disabled
and enabled, proving the user module degrades instead of failing and
the UI-facing endpoint flips its verdicts.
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
from erp_core import errors
from erp_core.db import close_pool
from erp_core.deps import RequestContext, get_request_context
from erp_core.modules.manifest import load_manifest
from erp_core.modules.registration import Module, ModuleEntry
from erp_core.registries import build_engine_registries
from erp_core.testing import create_identity_user, delete_identity_user
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")

pytestmark = pytest.mark.db

_MANIFESTS = {
    "courier": (
        (
            "name: courier\ntitle: Courier\nversion: 1.0.0\n"
            "provides:\n  features: [post.send, post.tracking]\n"
        ),
    ),
    "shop": (
        (
            "name: shop\ntitle: Shop\nversion: 1.0.0\n"
            "uses:\n  - feature: post.send\n    fallback: skip\n    reason: Order confirmations\n"
        ),
    ),
    "ledger": (
        (
            "name: ledger\ntitle: Ledger\nversion: 1.0.0\n"
            "uses:\n  - feature: post.send\n    fallback: error\n"
        ),
    ),
}


class CourierModule(Module):
    """Scratch provider: ``post.send`` runs, ``post.tracking`` is a flag."""

    name = "courier"

    def register(self, ctx: Any) -> None:
        async def send(to: str, body: str) -> str:
            return f"sent to {to}: {body}"

        ctx.features.provide("post.send", send)
        ctx.features.provide("post.tracking")


class ShopModule(Module):
    """Scratch user: installs and runs with and without ``courier``."""

    name = "shop"

    def register(self, ctx: Any) -> None:
        return None


@pytest_asyncio.fixture
async def post(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[dict[str, Any]]:
    """Scratch tenant, throwaway manifests, and registries with a real provider."""
    modules_dir = tmp_path_factory.mktemp("modules217")
    for name, (body,) in _MANIFESTS.items():
        module_dir = modules_dir / name
        module_dir.mkdir()
        (module_dir / "module.yaml").write_text(body)
    monkeypatch.setenv("JUSTERP_MODULES_DIR", str(modules_dir))

    admin = await asyncpg.connect(ADMIN_DSN)
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    await create_identity_user(admin, user_id, f"feat217-{user_id.hex}@test.example")
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        "Feat217",
        f"f217-{tenant_id.hex[:12]}",
    )
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
    )
    role_id = await admin.fetchval(
        "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, 'Tenant Admin') RETURNING id",
        uuid.uuid4(),
        tenant_id,
    )
    await admin.execute(
        "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
        tenant_id,
        user_id,
        role_id,
    )
    for name in ("courier", "shop", "ledger"):
        await admin.execute("DELETE FROM meta.installed_module WHERE name = $1", name)
    for name in ("courier", "shop", "ledger"):
        await admin.execute(
            "INSERT INTO meta.installed_module (name, version, state)"
            " VALUES ($1, '1.0.0', 'installed')",
            name,
        )
    registries = await build_engine_registries(
        {
            "courier": ModuleEntry(
                manifest=load_manifest(modules_dir / "courier" / "module.yaml"),
                module=CourierModule(),
            ),
            "shop": ModuleEntry(
                manifest=load_manifest(modules_dir / "shop" / "module.yaml"),
                module=ShopModule(),
            ),
        }
    )
    try:
        yield {"tenant_id": tenant_id, "user_id": user_id, "registries": registries}
    finally:
        try:
            await admin.execute("DELETE FROM meta.tenant_module WHERE tenant_id = $1", tenant_id)
            for name in ("courier", "shop", "ledger"):
                await admin.execute("DELETE FROM meta.installed_module WHERE name = $1", name)
            await admin.execute("DELETE FROM core.user_role WHERE tenant_id = $1", tenant_id)
            await admin.execute("DELETE FROM core.role WHERE tenant_id = $1", tenant_id)
            await admin.execute('DELETE FROM core."user" WHERE id = $1', user_id)
            await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
            await delete_identity_user(admin, user_id)
        finally:
            await admin.close()


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
    # The registries built above publish process singletons behind
    # ``ctx.features`` / ``ctx.services``: put back what was there, so later
    # suites in the same process still see the installed modules.
    from erp_core.modules.features import (
        get_feature_manifests,
        get_feature_registry,
        invalidate_feature_cache,
        set_feature_manifests,
        set_feature_registry,
    )
    from erp_core.services import get_service_registry, set_service_registry

    previous = (get_feature_registry(), get_feature_manifests(), get_service_registry())
    yield
    await close_pool()
    set_feature_registry(previous[0])
    set_feature_manifests(previous[1])
    set_service_registry(previous[2])
    invalidate_feature_cache()


def _app_for(member: dict[str, Any], roles: tuple[str, ...]) -> FastAPI:
    app = create_app()
    app.state.engine_registries = member["registries"]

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


async def test_features_flips_with_provider_enablement(post: dict[str, Any]) -> None:
    app = _app_for(post, ("Tenant Admin",))

    async def _verdicts() -> dict[str, Any]:
        body = (await _request(app, "GET", "/api/v1/meta/features")).json()
        assert isinstance(body["features"], list)
        return {row["id"]: row for row in body["features"]}

    before = await _verdicts()
    assert before["post.send"]["available"] is False
    assert before["post.send"]["provider"] == "courier"
    assert "not enabled" in (before["post.send"]["reason"] or "")
    assert before["post.tracking"]["available"] is False
    # Kernel flags need nobody enabled: always on (§9.11).
    assert before["views.kanban"]["available"] is True
    assert before["views.kanban"]["provider"] == "core"

    enable = await _request(app, "POST", "/api/v1/modules/courier/enable", json={})
    assert enable.status_code == 200, enable.text

    after = await _verdicts()
    assert after["post.send"]["available"] is True
    assert after["post.tracking"]["available"] is True


async def test_features_readable_by_any_member(post: dict[str, Any]) -> None:
    app = _app_for(post, ())

    response = await _request(app, "GET", "/api/v1/meta/features")

    assert response.status_code == 200
    assert {row["id"] for row in response.json()["features"]} >= {
        "post.send",
        "post.tracking",
        "views.kanban",
    }


async def test_features_etag_304(post: dict[str, Any]) -> None:
    app = _app_for(post, ("Tenant Admin",))

    first = await _request(app, "GET", "/api/v1/meta/features")
    assert first.status_code == 200
    etag = first.headers["etag"]
    second = await _request(app, "GET", "/api/v1/meta/features", headers={"If-None-Match": etag})

    assert second.status_code == 304


async def test_catalog_carries_degradation(post: dict[str, Any]) -> None:
    app = _app_for(post, ("Tenant Admin",))

    body = (await _request(app, "GET", "/api/v1/modules")).json()
    by_name = {row["name"]: row for row in body}
    # The provider ships in this build: nothing is unmet.
    assert by_name["shop"]["unmet_uses"] == []
    assert by_name["ledger"]["unmet_uses"] == []

    detail = (await _request(app, "GET", "/api/v1/modules/shop")).json()
    assert detail["uses"] == [
        {"feature": "post.send", "fallback": "skip", "reason": "Order confirmations"}
    ]
    assert detail["provides_features"] == []
    courier = (await _request(app, "GET", "/api/v1/modules/courier")).json()
    assert courier["provides_features"] == ["post.send", "post.tracking"]
    assert courier["uses"] == []


async def test_catalog_names_unmet_uses_without_provider(
    post: dict[str, Any], tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    lonely = tmp_path / "lonely"
    lonely.mkdir()
    (lonely / "module.yaml").write_text(
        "name: lonely\ntitle: Lonely\nversion: 1.0.0\n"
        "uses:\n  - feature: post.send\n    fallback: skip\n"
    )
    monkeypatch.setenv("JUSTERP_MODULES_DIR", str(tmp_path))
    app = _app_for(post, ("Tenant Admin",))

    body = (await _request(app, "GET", "/api/v1/modules")).json()
    by_name = {row["name"]: row for row in body}

    assert by_name["lonely"]["unmet_uses"] == [
        {"feature": "post.send", "fallback": "skip", "providers": []}
    ]


async def test_feature_unavailable_maps_to_503(post: dict[str, Any]) -> None:
    app = _app_for(post, ("Tenant Admin",))

    @app.get("/api/v1/_test/needs-post")
    async def _needs_post(request: Request) -> JSONResponse:
        del request
        raise errors.FeatureUnavailable(
            "Feature 'post.send' is unavailable: no provider here.",
            feature="post.send",
        )

    response = await _request(app, "GET", "/api/v1/_test/needs-post")

    assert response.status_code == 503
    assert response.json() == {
        "type": "feature_unavailable",
        "title": "Feature unavailable",
        "status": 503,
        "detail": "Feature 'post.send' is unavailable: no provider here.",
        "details": {"feature": "post.send"},
    }


async def test_hook_context_sees_features(post: dict[str, Any]) -> None:
    """``ctx.features`` on the request path degrades for a disabled provider."""
    from erp_api.resource.write import RequestHookContext
    from erp_core.db import EngineTransaction
    from erp_core.engine import EngineHandle
    from erp_core.modules.features import FeatureSkipped

    member = post
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        tenant_id = UUID(str(member["tenant_id"]))
        user_id = UUID(str(member["user_id"]))
        tx = EngineTransaction(admin, tenant_id=tenant_id)
        engine = EngineHandle(
            tx=tx, registries=member["registries"], tenant_id=tenant_id, user_id=user_id
        )
        hook_ctx = RequestHookContext(tenant_id=tenant_id, user_id=user_id, engine=engine)
        assert await hook_ctx.features.available("post.send") is False
        skipped = await hook_ctx.features.call("post.send", "ada", "hi")
        assert isinstance(skipped, FeatureSkipped)
        assert hook_ctx.services.optional("courier.rates") is None
    finally:
        await admin.close()
