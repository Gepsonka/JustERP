"""Tests for GET /api/v1/me behind the JWT request context."""

from __future__ import annotations

from erp_api.main import create_app
from erp_core.deps import RequestContext, get_request_context
from fastapi import FastAPI
from fastapi.testclient import TestClient


def _app_with_context(ctx: RequestContext) -> FastAPI:
    app = create_app()

    def _override() -> RequestContext:
        return ctx

    app.dependency_overrides[get_request_context] = _override
    return app


def test_me_returns_request_context() -> None:
    ctx = RequestContext(
        user_id="user-123",
        tenant_id="tenant-abc",
        roles=("Tenant Admin",),
        platform_admin=False,
    )
    client = TestClient(_app_with_context(ctx))

    r = client.get("/api/v1/me")

    assert r.status_code == 200
    assert r.json() == {
        "user_id": "user-123",
        "tenant_id": "tenant-abc",
        "roles": ["Tenant Admin"],
        "platform_admin": False,
    }


def test_me_without_token_is_401() -> None:
    client = TestClient(create_app())

    r = client.get("/api/v1/me")

    assert r.status_code == 401
    assert r.headers["www-authenticate"] == "Bearer"
