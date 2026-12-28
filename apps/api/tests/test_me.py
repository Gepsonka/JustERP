"""Tests for GET /api/v1/me behind the JWT request context."""

from __future__ import annotations

from typing import Any

from erp_api.main import create_app, get_left_tenant
from erp_core.deps import RequestContext, get_request_context
from fastapi import FastAPI
from fastapi.testclient import TestClient


def _app_with_context(ctx: RequestContext) -> FastAPI:
    app = create_app()

    def _override() -> RequestContext:
        return ctx

    app.dependency_overrides[get_request_context] = _override
    app.dependency_overrides[get_left_tenant] = lambda: None  # no database here
    return app


def test_me_returns_request_context() -> None:
    ctx = RequestContext(
        user_id="user-123",
        tenant_id="tenant-abc",
        roles=("Tenant Admin",),
        platform_admin=False,
        principal_type="user",
        scopes=(),
    )
    client = TestClient(_app_with_context(ctx))

    r = client.get("/api/v1/me")

    assert r.status_code == 200
    assert r.json() == {
        "user_id": "user-123",
        "tenant_id": "tenant-abc",
        "roles": ["Tenant Admin"],
        "platform_admin": False,
        "principal_type": "user",
        "scopes": [],
        "left_tenant": None,
    }


def test_me_without_token_is_401() -> None:
    client = TestClient(create_app())

    r = client.get("/api/v1/me")

    assert r.status_code == 401
    body = r.json()
    assert body["type"] == "unauthorized"
    assert body["status"] == 401
    assert body["title"] == "Sign-in required"
    assert body["detail"] == "Missing bearer token"
    assert r.headers["content-type"] == "application/problem+json"
    assert r.headers["www-authenticate"] == "Bearer"


def test_me_declares_bearer_security_in_openapi() -> None:
    spec: dict[str, Any] = TestClient(create_app()).get("/openapi.json").json()

    schemes = spec["components"]["securitySchemes"]
    assert schemes["HTTPBearer"] == {"type": "http", "scheme": "bearer"}
    operation = spec["paths"]["/api/v1/me"]["get"]
    assert {"HTTPBearer": []} in operation.get("security", [])
