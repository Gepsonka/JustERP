"""Rate limiting tests (issue #33, ARCHITECTURE.md §12 and §23).

Unit tests pin the sliding-window math; integration tests pin the HTTP
contract: ``429`` with ``Retry-After`` once a principal or tenant bucket
overflows, exempt health/docs/OpenAPI routes, no limiting without a bearer
token, and a kill switch via settings. Never keyed on client headers.
"""

from __future__ import annotations

import base64
import json
from typing import Any

import httpx
from erp_api.main import create_app
from erp_api.ratelimit import RateLimiter, extract_principal
from erp_api.settings import ApiSettings
from erp_core.deps import RequestContext, get_request_context
from fastapi import FastAPI


def _token(*, tenant_id: str, subject: str) -> str:
    def _part(payload: object) -> str:
        return base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")

    return f"{_part({'alg': 'none'})}.{_part({'tenant_id': tenant_id, 'sub': subject})}.sig"


def test_extract_principal_accepts_jwt_shape() -> None:
    assert extract_principal(_token(tenant_id="t-1", subject="u-1")) == ("t-1", "u-1")


def test_extract_principal_rejects_non_jwt() -> None:
    assert extract_principal("not-a-token") is None
    assert extract_principal("") is None


def test_extract_principal_rejects_missing_claims() -> None:
    def _part(payload: object) -> str:
        return base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")

    header = _part({"alg": "none"})
    assert extract_principal(f"{header}.{_part({'sub': 'u'})}.sig") is None
    assert extract_principal(f"{header}.{_part({'tenant_id': 't'})}.sig") is None
    assert extract_principal(f"{header}.{_part({})}.sig") is None
    assert extract_principal(f"{header}.!!!.sig") is None


def test_sliding_window_rejects_over_limit_then_recovers() -> None:
    limiter = RateLimiter()
    assert limiter.check("k", limit=2, window=60.0, now=100.0) is None
    assert limiter.check("k", limit=2, window=60.0, now=101.0) is None
    retry_after = limiter.check("k", limit=2, window=60.0, now=102.0)
    assert retry_after is not None
    assert retry_after == 100.0 + 60.0 - 102.0
    # Oldest hit ages out: the window slides, the bucket recovers.
    assert limiter.check("k", limit=2, window=60.0, now=161.0) is None


def test_buckets_are_independent_per_key() -> None:
    limiter = RateLimiter()
    assert limiter.check("a", limit=1, window=60.0, now=10.0) is None
    assert limiter.check("b", limit=1, window=60.0, now=10.0) is None
    assert limiter.check("a", limit=1, window=60.0, now=11.0) is not None
    assert limiter.check("b", limit=1, window=60.0, now=11.0) is not None


def _app_with_limits(**overrides: Any) -> FastAPI:
    settings = ApiSettings()
    settings.rate_limit_enabled = overrides.get("rate_limit_enabled", True)
    settings.rate_limit_max_requests = overrides.get("rate_limit_max_requests", 2)
    settings.rate_limit_window_seconds = overrides.get("rate_limit_window_seconds", 60.0)
    settings.rate_limit_tenant_max_requests = overrides.get(
        "rate_limit_tenant_max_requests", 1_000_000
    )
    settings.rate_limit_tenant_window_seconds = 60.0
    app = create_app(settings)

    def _override() -> RequestContext:
        return RequestContext(
            user_id="u-1",
            tenant_id="t-1",
            roles=("Tenant Admin",),
            platform_admin=False,
            principal_type="user",
            scopes=(),
        )

    app.dependency_overrides[get_request_context] = _override
    return app


async def _get(app: FastAPI, path: str, **kwargs: Any) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.get(path, **kwargs)


async def test_principal_bucket_returns_429_with_retry_after() -> None:
    app = _app_with_limits()
    headers = {"authorization": f"Bearer {_token(tenant_id='t-1', subject='u-1')}"}
    assert (await _get(app, "/api/v1/me", headers=headers)).status_code == 200
    assert (await _get(app, "/api/v1/me", headers=headers)).status_code == 200

    limited = await _get(app, "/api/v1/me", headers=headers)
    assert limited.status_code == 429
    assert limited.headers["retry-after"].isdigit()
    assert int(limited.headers["retry-after"]) >= 1
    assert limited.json()["type"] == "rate_limited"


async def test_exempt_routes_never_count() -> None:
    app = _app_with_limits()
    headers = {"authorization": f"Bearer {_token(tenant_id='t-9', subject='u-9')}"}
    for _ in range(5):
        assert (await _get(app, "/health", headers=headers)).status_code == 200
        assert (await _get(app, "/openapi.json", headers=headers)).status_code == 200
    # ``GET /api/v1/openapi.json`` is exempt too, but it needs a real tenant
    # transaction (membership check), so its exemption is pinned by
    # ``test_tenant_openapi.py::test_tenant_openapi_route_is_rate_limit_exempt``.


async def test_requests_without_bearer_token_are_not_limited() -> None:
    app = _app_with_limits()
    for _ in range(5):
        assert (await _get(app, "/api/v1/me")).status_code == 200


async def test_limiting_can_be_disabled() -> None:
    app = _app_with_limits(rate_limit_enabled=False)
    headers = {"authorization": f"Bearer {_token(tenant_id='t-7', subject='u-7')}"}
    for _ in range(5):
        assert (await _get(app, "/api/v1/me", headers=headers)).status_code == 200


async def test_tenant_bucket_limits_across_principals() -> None:
    app = _app_with_limits(rate_limit_max_requests=1_000_000, rate_limit_tenant_max_requests=2)
    first = {"authorization": f"Bearer {_token(tenant_id='t-5', subject='u-a')}"}
    second = {"authorization": f"Bearer {_token(tenant_id='t-5', subject='u-b')}"}
    assert (await _get(app, "/api/v1/me", headers=first)).status_code == 200
    assert (await _get(app, "/api/v1/me", headers=second)).status_code == 200
    assert (await _get(app, "/api/v1/me", headers=first)).status_code == 429
