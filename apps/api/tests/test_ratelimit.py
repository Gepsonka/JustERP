"""Rate limiting tests (issue #33, ARCHITECTURE.md §12 and §23).

Unit tests pin the sliding-window math. App tests pin the HTTP contract:
``429`` with ``Retry-After`` once a principal or tenant bucket overflows,
exempt health/docs/OpenAPI routes, a kill switch, and — critically — that
only VERIFIED principals reach a tenant or user bucket. Forged tokens get
``401`` from authentication before the limiter ever sees them, so an
attacker naming a victim tenant cannot burn the victim's budget. Those
guarantees run against the real auth chain with a stub verifier
(``pytest.mark.db``); the no-database tests below only cover wiring with a
stubbed context.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from typing import Any, cast
from uuid import UUID

import asyncpg
import httpx
import pytest
import pytest_asyncio
from erp_api.main import create_app, get_left_tenant
from erp_api.settings import ApiSettings
from erp_core.auth import JwtVerifier, TokenVerificationError
from erp_core.db import close_pool
from erp_core.deps import RequestContext, configure_verifier, get_request_context
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.testing import create_identity_user, delete_identity_user
from fastapi import FastAPI

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")


def test_sliding_window_rejects_over_limit_then_recovers() -> None:
    from erp_api.ratelimit import RateLimiter

    limiter = RateLimiter()
    assert limiter.check("k", limit=2, window=60.0, now=100.0) is None
    assert limiter.check("k", limit=2, window=60.0, now=101.0) is None
    retry_after = limiter.check("k", limit=2, window=60.0, now=102.0)
    assert retry_after is not None
    assert retry_after == 100.0 + 60.0 - 102.0
    # Oldest hit ages out: the window slides, the bucket recovers.
    assert limiter.check("k", limit=2, window=60.0, now=161.0) is None


def test_buckets_are_independent_per_key() -> None:
    from erp_api.ratelimit import RateLimiter

    limiter = RateLimiter()
    assert limiter.check("a", limit=1, window=60.0, now=10.0) is None
    assert limiter.check("b", limit=1, window=60.0, now=10.0) is None
    assert limiter.check("a", limit=1, window=60.0, now=11.0) is not None
    assert limiter.check("b", limit=1, window=60.0, now=11.0) is not None


def _stub_app(**overrides: Any) -> FastAPI:
    """App with a stubbed context: exercises limiter wiring, not auth."""
    settings = ApiSettings()
    settings.rate_limit_enabled = overrides.get("rate_limit_enabled", True)
    settings.rate_limit_max_requests = overrides.get("rate_limit_max_requests", 2)
    settings.rate_limit_window_seconds = overrides.get("rate_limit_window_seconds", 60.0)
    settings.rate_limit_tenant_max_requests = overrides.get(
        "rate_limit_tenant_max_requests", 1_000_000
    )
    settings.rate_limit_tenant_window_seconds = 60.0
    # The IP guard default (off) applies unless a test enables it: the
    # setting is only ever overridden here, never given a new default.
    if "rate_limit_ip_max_requests" in overrides:
        settings.rate_limit_ip_max_requests = overrides["rate_limit_ip_max_requests"]
    settings.rate_limit_ip_window_seconds = overrides.get("rate_limit_ip_window_seconds", 60.0)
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
    app.dependency_overrides[get_left_tenant] = lambda: None  # no database here
    return app


async def _get(app: FastAPI, path: str, **kwargs: Any) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.get(path, **kwargs)


async def test_principal_bucket_returns_429_with_retry_after() -> None:
    app = _stub_app()
    assert (await _get(app, "/api/v1/me")).status_code == 200
    assert (await _get(app, "/api/v1/me")).status_code == 200

    limited = await _get(app, "/api/v1/me")
    assert limited.status_code == 429
    assert limited.headers["retry-after"].isdigit()
    assert int(limited.headers["retry-after"]) >= 1
    assert limited.json()["type"] == "rate_limited"
    assert limited.json()["retry_after"] == int(limited.headers["retry-after"])


async def test_exempt_routes_never_count() -> None:
    app = _stub_app()
    for _ in range(5):
        assert (await _get(app, "/health")).status_code == 200
        assert (await _get(app, "/openapi.json")).status_code == 200


def test_ip_guard_is_disabled_by_default() -> None:
    assert ApiSettings().rate_limit_ip_max_requests == 0


async def test_many_requests_are_never_ip_limited_by_default() -> None:
    app = _stub_app(rate_limit_max_requests=1_000_000, rate_limit_tenant_max_requests=1_000_000)
    for _ in range(60):
        assert (await _get(app, "/api/v1/me")).status_code == 200


async def test_ip_guard_limits_when_enabled() -> None:
    app = _stub_app(
        rate_limit_max_requests=1_000_000,
        rate_limit_tenant_max_requests=1_000_000,
        rate_limit_ip_max_requests=3,
    )
    for _ in range(3):
        assert (await _get(app, "/api/v1/me")).status_code == 200
    limited = await _get(app, "/api/v1/me")
    assert limited.status_code == 429
    assert limited.headers["retry-after"].isdigit()
    assert limited.json()["type"] == "rate_limited"


@pytest.mark.parametrize("path", ["/internal/v1/token-claims/x", "/api/v1/me"])
async def test_the_internal_secret_buys_no_exemption_from_the_ip_guard(
    monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    """The sign-in service talks to the internal listener, never the public app (#362)."""
    monkeypatch.setenv("AUTH_INTERNAL_SECRET", "flood-362")
    app = _stub_app(
        rate_limit_max_requests=1_000_000,
        rate_limit_tenant_max_requests=1_000_000,
        rate_limit_ip_max_requests=2,
    )
    trusted = {"Authorization": "Bearer flood-362"}
    for _ in range(2):
        assert (await _get(app, path, headers=trusted)).status_code != 429
    assert (await _get(app, path, headers=trusted)).status_code == 429


async def test_tenant_limit_applies_with_ip_guard_installed() -> None:
    app = _stub_app(
        rate_limit_max_requests=1_000_000,
        rate_limit_tenant_max_requests=2,
        rate_limit_ip_max_requests=1000,
    )
    assert (await _get(app, "/api/v1/me")).status_code == 200
    assert (await _get(app, "/api/v1/me")).status_code == 200
    # The tenant bucket trips long before the generous IP bucket would.
    assert (await _get(app, "/api/v1/me")).status_code == 429


async def test_limiting_can_be_disabled() -> None:
    app = _stub_app(rate_limit_enabled=False)
    for _ in range(5):
        assert (await _get(app, "/api/v1/me")).status_code == 200


async def test_tenant_bucket_limits_total_usage() -> None:
    app = _stub_app(rate_limit_max_requests=1_000_000, rate_limit_tenant_max_requests=2)
    assert (await _get(app, "/api/v1/me")).status_code == 200
    assert (await _get(app, "/api/v1/me")).status_code == 200
    assert (await _get(app, "/api/v1/me")).status_code == 429


class _StubVerifier:
    """Test verifier: known tokens map to claims, anything else is forged."""

    def __init__(self, claims_by_token: dict[str, dict[str, Any]]) -> None:
        self._claims = claims_by_token

    async def verify_token(self, token: str) -> dict[str, Any]:
        try:
            return self._claims[token]
        except KeyError:
            raise TokenVerificationError(f"unknown test token: {token!r}") from None


async def _make_member(admin: asyncpg.Connection, tag: str, role: str) -> dict[str, UUID]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    await create_identity_user(admin, user_id, f"ratelimit33-{tag}-{user_id.hex}@test.example")
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"RateLimit33 {tag}",
        f"rl33-{tag}-{tenant_id.hex[:12]}",
    )
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
    )
    role_id = await admin.fetchval(
        "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, $3) RETURNING id",
        uuid.uuid4(),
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


@pytest_asyncio.fixture
async def verified_tenants() -> AsyncIterator[dict[str, Any]]:
    """One tenant, two users, one service account, behind a stub verifier."""
    from erp_core import deps

    admin = await asyncpg.connect(ADMIN_DSN)
    first = await _make_member(admin, "first", "Tenant Admin")
    tenant_id = first["tenant_id"]
    second = await _make_member(admin, "second", "Tenant Admin")
    # Second member lives in the same tenant: repoint active_tenant_id first
    # (it references the spare tenant row), then drop the spare tenant.
    await admin.execute(
        'UPDATE core."user" SET active_tenant_id = $1 WHERE id = $2',
        tenant_id,
        second["user_id"],
    )
    await admin.execute("DELETE FROM core.user_role WHERE tenant_id = $1", second["tenant_id"])
    await admin.execute("DELETE FROM core.role WHERE tenant_id = $1", second["tenant_id"])
    await admin.execute("DELETE FROM core.tenant WHERE id = $1", second["tenant_id"])
    role_id = await admin.fetchval(
        "SELECT id FROM core.role WHERE tenant_id = $1 AND name = 'Tenant Admin'", tenant_id
    )
    await admin.execute(
        "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
        tenant_id,
        second["user_id"],
        role_id,
    )
    await admin.execute(
        'UPDATE core."user" SET active_tenant_id = $1 WHERE id = $2',
        tenant_id,
        second["user_id"],
    )
    service_user_id = uuid.uuid4()
    await create_identity_user(
        admin, service_user_id, f"ratelimit33-svc-{service_user_id.hex}@test.example"
    )
    account_id = await admin.fetchval(
        "INSERT INTO core.service_account (tenant_id, auth_user_id, name, granted_by)"
        " VALUES ($1, $2, 'Shop', $3) RETURNING id",
        tenant_id,
        service_user_id,
        first["user_id"],
    )
    secret_id = await admin.fetchval(
        "INSERT INTO core.service_account_secret"
        " (tenant_id, account_id, secret_hash, hint, created_by)"
        " VALUES ($1, $2, $3, 'abcd', $4) RETURNING id",
        tenant_id,
        account_id,
        service_user_id.hex * 2,
        first["user_id"],
    )

    def _claims(user_id: UUID, principal_type: str) -> dict[str, Any]:
        return {
            "sub": str(user_id),
            "tenant_id": str(tenant_id),
            "roles": ["Tenant Admin"],
            "principal_type": principal_type,
            "scopes": [],
        }

    tokens = {
        "tok-first": _claims(first["user_id"], "user"),
        "tok-second": _claims(second["user_id"], "user"),
        "tok-service": {
            **_claims(service_user_id, "service"),
            "secret_id": str(secret_id),
        },
    }
    previous = deps._verifier
    configure_verifier(cast("JwtVerifier", _StubVerifier(tokens)))
    try:
        yield {"tenant_id": tenant_id, "tokens": tokens}
    finally:
        try:
            configure_verifier(previous)
            await admin.execute("DELETE FROM core.service_account WHERE tenant_id = $1", tenant_id)
            await admin.execute("DELETE FROM core.user_role WHERE tenant_id = $1", tenant_id)
            await admin.execute("DELETE FROM core.role WHERE tenant_id = $1", tenant_id)
            for uid in (first["user_id"], second["user_id"], service_user_id):
                await admin.execute('DELETE FROM core."user" WHERE id = $1', uid)
            await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
            for uid in (first["user_id"], second["user_id"], service_user_id):
                await delete_identity_user(admin, uid)
        finally:
            invalidate_all_cached()
            await admin.close()


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
    yield
    await close_pool()


def _verified_app(**overrides: Any) -> FastAPI:
    """App on the real auth chain (stub verifier): no context overrides."""
    settings = ApiSettings()
    settings.rate_limit_enabled = overrides.get("rate_limit_enabled", True)
    settings.rate_limit_max_requests = overrides.get("rate_limit_max_requests", 1_000_000)
    settings.rate_limit_window_seconds = overrides.get("rate_limit_window_seconds", 60.0)
    settings.rate_limit_tenant_max_requests = overrides.get(
        "rate_limit_tenant_max_requests", 1_000_000
    )
    settings.rate_limit_tenant_window_seconds = overrides.get(
        "rate_limit_tenant_window_seconds", 60.0
    )
    return create_app(settings)


async def _authed_get(app: FastAPI, token: str) -> httpx.Response:
    return await _get(app, "/api/v1/me", headers={"authorization": f"Bearer {token}"})


@pytest.mark.db
async def test_forged_tokens_never_touch_tenant_buckets(
    verified_tenants: dict[str, Any],
) -> None:
    """A forged flood naming the victim tenant costs its real users nothing."""
    app = _verified_app(rate_limit_tenant_max_requests=2)
    for _ in range(10):
        forged = await _authed_get(app, "tok-forged")
        assert forged.status_code == 401

    # The tenant bucket holds exactly the two real hits, not the ten forged.
    assert (await _authed_get(app, "tok-first")).status_code == 200
    assert (await _authed_get(app, "tok-first")).status_code == 200
    assert (await _authed_get(app, "tok-first")).status_code == 429


@pytest.mark.db
async def test_verified_user_over_limit_gets_429(verified_tenants: dict[str, Any]) -> None:
    app = _verified_app(rate_limit_max_requests=2)
    assert (await _authed_get(app, "tok-first")).status_code == 200
    assert (await _authed_get(app, "tok-first")).status_code == 200

    limited = await _authed_get(app, "tok-first")
    assert limited.status_code == 429
    assert limited.headers["retry-after"].isdigit()
    assert limited.json()["type"] == "rate_limited"


@pytest.mark.db
async def test_other_user_unaffected_until_tenant_bucket_trips(
    verified_tenants: dict[str, Any],
) -> None:
    app = _verified_app(rate_limit_max_requests=2)
    assert (await _authed_get(app, "tok-first")).status_code == 200
    assert (await _authed_get(app, "tok-first")).status_code == 200
    assert (await _authed_get(app, "tok-first")).status_code == 429
    # A different user in the same tenant has their own principal bucket.
    assert (await _authed_get(app, "tok-second")).status_code == 200


@pytest.mark.db
async def test_service_principal_has_its_own_bucket(
    verified_tenants: dict[str, Any],
) -> None:
    app = _verified_app(rate_limit_max_requests=1)
    assert (await _authed_get(app, "tok-first")).status_code == 200
    # Same tenant, different principal kind: not the user's bucket.
    assert (await _authed_get(app, "tok-service")).status_code == 200
    assert (await _authed_get(app, "tok-first")).status_code == 429
    assert (await _authed_get(app, "tok-service")).status_code == 429
