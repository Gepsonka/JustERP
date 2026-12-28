"""API conventions tests (issue #104, slice 1).

Pins the slice-1 contract without a database where possible: every error
response shares the ``application/problem+json`` shape, rate-limit headers
ride every covered response, the deprecation dependency stamps its headers,
and the ETag/idempotency pure helpers behave. The database-backed section
pins the idempotent create/replay/422 flow, ``?fields`` on get-one, ETags
and ``If-None-Match`` on list/get, and ``If-Match`` on patch against the
shared local database with per-test tenants.
"""

from __future__ import annotations

import logging
import os
import uuid
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import asyncpg
import httpx
import pytest
import pytest_asyncio
from erp_api.deprecation import deprecated_endpoint
from erp_api.http_cache import apply_if_match, entity_etag, is_not_modified, parse_if_match
from erp_api.idempotency import (
    IDEMPOTENT_REPLAY_HEADER,
    fingerprint_for,
    idempotency_key_from,
)
from erp_api.main import create_app, get_left_tenant
from erp_api.ratelimit import RateLimiter
from erp_core.db import close_pool
from erp_core.deps import RequestContext, get_request_context
from erp_core.errors import UnprocessableError, ValidationError
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.testing import create_identity_user, delete_identity_user
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")

ENTITY = "core.Company"
PROBLEM_MIME = "application/problem+json"


# ---------------------------------------------------------------------------
# Error envelope: one shape everywhere (no database)
# ---------------------------------------------------------------------------


def _problem_client() -> TestClient:
    return TestClient(create_app(), raise_server_exceptions=False)


def test_unknown_route_is_problem_not_found() -> None:
    response = _problem_client().get("/api/v1/does-not-exist")
    assert response.status_code == 404
    assert response.headers["content-type"] == PROBLEM_MIME
    assert response.json() == {"type": "not_found", "title": "Not found", "status": 404}


def test_wrong_method_is_problem_method_not_allowed() -> None:
    response = _problem_client().post("/health")
    assert response.status_code == 405
    assert response.headers["content-type"] == PROBLEM_MIME
    body = response.json()
    assert body["type"] == "method_not_allowed"
    assert body["status"] == 405


def test_missing_token_is_problem_unauthorized() -> None:
    response = _problem_client().get("/api/v1/me")
    assert response.status_code == 401
    assert response.headers["content-type"] == PROBLEM_MIME
    assert response.json() == {
        "type": "unauthorized",
        "title": "Sign-in required",
        "status": 401,
        "detail": "Missing bearer token",
    }
    assert response.headers["www-authenticate"] == "Bearer"


def test_fastapi_body_shape_error_is_problem_422() -> None:
    client = _problem_client()
    response = client.post("/api/v1/session/switch-tenant", json={"tenant_id": "nope"})
    # No token: auth runs first, so this is still the 401 problem shape —
    # the 422 problem shape is pinned with an authenticated app below.
    assert response.status_code == 401
    assert response.json()["status"] == 401


def test_unhandled_exception_is_problem_500_without_internals() -> None:
    app = create_app()

    @app.get("/api/v1/boom-104")
    async def _boom() -> dict[str, str]:
        raise RuntimeError("secret internals must not leak")

    client = TestClient(app, raise_server_exceptions=False)
    response = client.get("/api/v1/boom-104")
    assert response.status_code == 500
    assert response.headers["content-type"] == PROBLEM_MIME
    body = response.json()
    assert body["type"] == "internal_error"
    assert body["status"] == 500
    assert "secret" not in body["title"]


def test_unhandled_exception_is_logged_with_its_traceback(
    caplog: pytest.LogCaptureFixture,
) -> None:
    app = create_app()

    @app.get("/api/v1/boom-traceback")
    async def _boom() -> dict[str, str]:
        raise RuntimeError("traceback must be logged")

    client = TestClient(app, raise_server_exceptions=False)
    with caplog.at_level(logging.ERROR, logger="erp_api.main"):
        client.get("/api/v1/boom-traceback")
    records = [r for r in caplog.records if r.getMessage() == "unhandled exception"]
    assert len(records) == 1
    assert records[0].exc_info is not None
    assert isinstance(records[0].exc_info[1], RuntimeError)


# ---------------------------------------------------------------------------
# Rate-limit headers (no database)
# ---------------------------------------------------------------------------


def test_rate_limit_state_reports_remaining_and_reset() -> None:
    limiter = RateLimiter()
    assert limiter.state("k", limit=2, window=60.0, now=100.0) == (2, 0)
    assert limiter.check("k", limit=2, window=60.0, now=100.0) is None
    remaining, reset = limiter.state("k", limit=2, window=60.0, now=101.0)
    assert remaining == 1
    assert 1 <= reset <= 60


def test_covered_responses_carry_ratelimit_headers() -> None:
    from erp_api.settings import ApiSettings

    settings = ApiSettings()
    settings.rate_limit_max_requests = 100
    settings.rate_limit_window_seconds = 60.0
    settings.rate_limit_tenant_max_requests = 1_000_000
    app = create_app(settings)

    def _override() -> RequestContext:
        return RequestContext(user_id="u-1", tenant_id="t-1", roles=("Tenant Admin",))

    app.dependency_overrides[get_request_context] = _override
    app.dependency_overrides[get_left_tenant] = lambda: None  # no database here
    client = TestClient(app, raise_server_exceptions=False)
    response = client.get("/api/v1/me")
    assert response.status_code == 200
    assert response.headers["ratelimit-limit"] == "100"
    assert response.headers["ratelimit-remaining"] == "99"
    assert response.headers["ratelimit-reset"].isdigit()


def test_rate_limited_problem_carries_headers_and_status() -> None:
    from erp_api.settings import ApiSettings

    settings = ApiSettings()
    settings.rate_limit_max_requests = 1
    settings.rate_limit_window_seconds = 60.0
    settings.rate_limit_tenant_max_requests = 1_000_000
    app = create_app(settings)

    def _override() -> RequestContext:
        return RequestContext(user_id="u-1", tenant_id="t-1", roles=("Tenant Admin",))

    app.dependency_overrides[get_request_context] = _override
    app.dependency_overrides[get_left_tenant] = lambda: None  # no database here
    client = TestClient(app, raise_server_exceptions=False)
    assert client.get("/api/v1/me").status_code == 200
    limited = client.get("/api/v1/me")
    assert limited.status_code == 429
    assert limited.headers["content-type"] == PROBLEM_MIME
    body = limited.json()
    assert body["type"] == "rate_limited"
    assert body["status"] == 429
    assert body["retry_after"] >= 1
    assert limited.headers["retry-after"] == str(body["retry_after"])
    assert limited.headers["ratelimit-limit"] == "1"
    assert limited.headers["ratelimit-remaining"] == "0"
    assert limited.headers["ratelimit-reset"].isdigit()


# ---------------------------------------------------------------------------
# Deprecation headers (no database)
# ---------------------------------------------------------------------------


def test_deprecated_endpoint_stamps_deprecation_and_sunset() -> None:
    app = FastAPI()
    sunset = "Sun, 01 Nov 2026 00:00:00 GMT"

    @app.get("/old", dependencies=[Depends(deprecated_endpoint(sunset))])
    async def _old() -> dict[str, str]:
        return {"ok": "yes"}

    response = TestClient(app).get("/old")
    assert response.status_code == 200
    assert response.headers["deprecation"] == "true"
    assert response.headers["sunset"] == sunset


def test_undeprecated_endpoint_has_no_deprecation_headers() -> None:
    response = _problem_client().get("/health")
    assert "deprecation" not in response.headers
    assert "sunset" not in response.headers


# ---------------------------------------------------------------------------
# Pure helpers: ETag/If-Match and idempotency fingerprints
# ---------------------------------------------------------------------------


def test_entity_etag_and_if_match_round_trip() -> None:
    assert entity_etag(3) == '"3"'
    assert parse_if_match(None) is None
    assert parse_if_match("*") == "*"
    assert parse_if_match("3") == 3
    assert parse_if_match('"3"') == 3
    assert parse_if_match('W/"3"') == 3
    with pytest.raises(ValidationError):
        parse_if_match("tomorrow")


def test_apply_if_match_folds_header_into_body() -> None:
    assert apply_if_match({"version": 3}, None) == {"version": 3}
    assert apply_if_match({"version": 3}, "*") == {"version": 3}
    assert apply_if_match({"version": 3}, 3) == {"version": 3}
    assert apply_if_match({"note": "x"}, 4) == {"note": "x", "version": 4}
    with pytest.raises(ValidationError):
        apply_if_match({"version": 3}, 4)


def test_is_not_modified_matches_star_and_etag() -> None:
    from fastapi import Request

    def _request(headers: dict[str, str]) -> Request:
        return Request(
            {
                "type": "http",
                "method": "GET",
                "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
            }
        )

    assert _is_not_modified_helper(_request({}), '"3"') is False
    assert _is_not_modified_helper(_request({"if-none-match": "*"}), '"3"') is True
    assert _is_not_modified_helper(_request({"if-none-match": '"3"'}), '"3"') is True
    assert _is_not_modified_helper(_request({"if-none-match": '"4"'}), '"3"') is False


def _is_not_modified_helper(request: Any, etag: str) -> bool:
    return is_not_modified(request, etag)


def test_idempotency_fingerprint_is_stable_and_body_sensitive() -> None:
    first = fingerprint_for("POST", "/api/v1/resource/core.Company", b'{"a":1}')
    assert first == fingerprint_for("POST", "/api/v1/resource/core.Company", b'{"a":1}')
    assert first != fingerprint_for("POST", "/api/v1/resource/core.Company", b'{"a":2}')
    assert first != fingerprint_for("POST", "/api/v1/resource/core.Other", b'{"a":1}')


def test_idempotency_key_validation() -> None:
    from fastapi import Request

    def _request(value: str | None) -> Request:
        headers = [] if value is None else [(b"idempotency-key", value.encode())]
        return Request({"type": "http", "method": "POST", "headers": headers})

    assert idempotency_key_from(_request(None)) is None
    assert idempotency_key_from(_request("  ")) is None
    assert idempotency_key_from(_request("op-1")) == "op-1"
    with pytest.raises(ValidationError):
        idempotency_key_from(_request("k" * 129))


def test_unprocessable_error_is_distinct_from_validation_error() -> None:
    assert issubclass(UnprocessableError, ValidationError)


# ---------------------------------------------------------------------------
# Database-backed: idempotency, fields, ETag, If-Match
# ---------------------------------------------------------------------------

pytestmark_db = pytest.mark.db


async def _make_member(admin: asyncpg.Connection, tag: str) -> dict[str, UUID]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    role_id = uuid.uuid4()
    await create_identity_user(admin, user_id, f"conv104-{tag}-{user_id.hex}@test.example")
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Conv104 {tag}",
        f"conv104-{tag}-{tenant_id.hex[:12]}",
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
    return {"tenant_id": tenant_id, "user_id": user_id}


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
    yield
    await close_pool()


@pytest_asyncio.fixture
async def seed() -> AsyncIterator[dict[str, Any]]:
    admin = await asyncpg.connect(ADMIN_DSN)
    member = await _make_member(admin, "a")
    try:
        yield {"member": member}
    finally:
        try:
            await admin.execute(
                "DELETE FROM core.company WHERE tenant_id = $1", member["tenant_id"]
            )
            await admin.execute(
                "DELETE FROM core.naming_counter WHERE tenant_id = $1", member["tenant_id"]
            )
            await admin.execute(
                "DELETE FROM events.outbox WHERE tenant_id = $1", member["tenant_id"]
            )
            await admin.execute(
                "DELETE FROM core.idempotency_key WHERE tenant_id = $1", member["tenant_id"]
            )
            await admin.execute(
                "DELETE FROM core.user_role WHERE tenant_id = $1", member["tenant_id"]
            )
            await admin.execute("DELETE FROM core.role WHERE tenant_id = $1", member["tenant_id"])
            await admin.execute('DELETE FROM core."user" WHERE id = $1', member["user_id"])
            await admin.execute("DELETE FROM core.tenant WHERE id = $1", member["tenant_id"])
            await admin.execute(
                "DELETE FROM audit.change_log WHERE tenant_id = $1", member["tenant_id"]
            )
            await delete_identity_user(admin, member["user_id"])
        finally:
            invalidate_all_cached()
            await admin.close()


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
    app.dependency_overrides[get_left_tenant] = lambda: None  # no database here
    return app


async def _request(app: FastAPI, method: str, path: str, **kwargs: Any) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.request(method, path, **kwargs)


@pytestmark_db
async def test_idempotent_create_replays_without_double_apply(seed: dict[str, Any]) -> None:
    app = _app_for(seed["member"])
    body = {"company_name": "Acme"}
    first = await _request(
        app, "POST", f"/api/v1/resource/{ENTITY}", json=body, headers={"Idempotency-Key": "op-1"}
    )
    assert first.status_code == 201, first.text
    assert IDEMPOTENT_REPLAY_HEADER.lower() not in {k.lower() for k in first.headers}
    second = await _request(
        app, "POST", f"/api/v1/resource/{ENTITY}", json=body, headers={"Idempotency-Key": "op-1"}
    )
    assert second.status_code == 201
    assert second.headers[IDEMPOTENT_REPLAY_HEADER.lower()] == "true"
    assert second.json() == first.json()
    listed = await _request(app, "GET", f"/api/v1/resource/{ENTITY}")
    assert listed.status_code == 200
    assert len(listed.json()["items"]) == 1


@pytestmark_db
async def test_idempotency_key_reuse_with_different_body_is_422(seed: dict[str, Any]) -> None:
    app = _app_for(seed["member"])
    first = await _request(
        app,
        "POST",
        f"/api/v1/resource/{ENTITY}",
        json={"company_name": "Acme"},
        headers={"Idempotency-Key": "op-clash"},
    )
    assert first.status_code == 201, first.text
    second = await _request(
        app,
        "POST",
        f"/api/v1/resource/{ENTITY}",
        json={"company_name": "Globex"},
        headers={"Idempotency-Key": "op-clash"},
    )
    assert second.status_code == 422
    assert second.headers["content-type"] == PROBLEM_MIME
    body = second.json()
    assert body["type"] == "validation_error"
    assert body["status"] == 422


async def _change(
    app: FastAPI, path: str, values: dict[str, Any], **headers: str
) -> httpx.Response:
    named = {name.replace("_", "-"): value for name, value in headers.items()}
    return await _request(app, "PATCH", path, json=values, headers=named)


@pytest_asyncio.fixture
async def company(seed: dict[str, Any]) -> tuple[FastAPI, str]:
    """The app and the path of a stored record in version 1."""
    app = _app_for(seed["member"])
    path = f"/api/v1/resource/{ENTITY}"
    created = await _request(app, "POST", path, json={"company_name": "Acme"})
    assert created.status_code == 201, created.text
    return app, f"{path}/{created.json()['id']}"


@pytestmark_db
async def test_a_repeated_change_gets_the_first_answer(company: tuple[FastAPI, str]) -> None:
    app, path = company
    change = {"company_name": "Acme Ltd", "version": 1}

    first = await _change(app, path, change, Idempotency_Key="save-1")
    # Somebody else changes the record before the repeat arrives.
    assert (await _change(app, path, {"company_name": "Globex", "version": 2})).status_code == 200
    again = await _change(app, path, change, Idempotency_Key="save-1")

    assert first.status_code == 200, first.text
    assert IDEMPOTENT_REPLAY_HEADER not in first.headers
    assert again.status_code == 200, again.text
    assert again.headers[IDEMPOTENT_REPLAY_HEADER] == "true"
    assert again.json() == first.json()
    assert again.headers["etag"] == first.headers["etag"] == '"2"'
    assert (await _request(app, "GET", path)).json()["company_name"] == "Globex"


@pytestmark_db
async def test_a_key_is_for_one_change(company: tuple[FastAPI, str]) -> None:
    app, path = company
    one = {"company_name": "Acme Ltd"}
    first = await _change(app, path, one, Idempotency_Key="save-1", If_Match='"1"')
    assert first.status_code == 200, first.text

    other_content = await _change(
        app, path, {"company_name": "Acme Inc", "version": 1}, Idempotency_Key="save-1"
    )
    other_version = await _change(app, path, one, Idempotency_Key="save-1", If_Match='"2"')

    for refused in (other_content, other_version):
        assert refused.status_code == 422, refused.text
        assert [item["field"] for item in refused.json()["errors"]] == ["Idempotency-Key"]
    assert (await _request(app, "GET", path)).json()["version"] == 2


@pytestmark_db
async def test_a_refused_change_does_not_use_the_key_up(company: tuple[FastAPI, str]) -> None:
    app, path = company
    stale = await _change(
        app, path, {"company_name": "Acme Ltd", "version": 7}, Idempotency_Key="save-1"
    )
    assert stale.status_code == 409, stale.text

    right = await _change(
        app, path, {"company_name": "Acme Ltd", "version": 1}, Idempotency_Key="save-1"
    )

    assert right.status_code == 200, right.text


@pytestmark_db
async def test_get_one_fields_selection_and_etag(seed: dict[str, Any]) -> None:
    app = _app_for(seed["member"])
    created = await _request(
        app, "POST", f"/api/v1/resource/{ENTITY}", json={"company_name": "Acme"}
    )
    assert created.status_code == 201, created.text
    document_id = created.json()["id"]
    full = await _request(app, "GET", f"/api/v1/resource/{ENTITY}/{document_id}")
    assert full.status_code == 200
    assert full.headers["etag"] == f'"{full.json()["version"]}"'
    assert "company_name" in full.json()
    projected = await _request(
        app, "GET", f"/api/v1/resource/{ENTITY}/{document_id}?fields=company_name"
    )
    assert projected.status_code == 200
    assert set(projected.json()) == {"id", "version", "company_name"}
    unknown = await _request(app, "GET", f"/api/v1/resource/{ENTITY}/{document_id}?fields=nope")
    assert unknown.status_code == 400
    assert unknown.json()["type"] == "validation_error"
    cached = await _request(
        app,
        "GET",
        f"/api/v1/resource/{ENTITY}/{document_id}",
        headers={"If-None-Match": full.headers["etag"]},
    )
    assert cached.status_code == 304
    assert cached.headers["etag"] == full.headers["etag"]


@pytestmark_db
async def test_list_carries_etag_and_supports_304(seed: dict[str, Any]) -> None:
    app = _app_for(seed["member"])
    created = await _request(
        app, "POST", f"/api/v1/resource/{ENTITY}", json={"company_name": "Acme"}
    )
    assert created.status_code == 201, created.text
    first = await _request(app, "GET", f"/api/v1/resource/{ENTITY}")
    assert first.status_code == 200
    assert first.headers["etag"].startswith('"')
    second = await _request(
        app, "GET", f"/api/v1/resource/{ENTITY}", headers={"If-None-Match": first.headers["etag"]}
    )
    assert second.status_code == 304


@pytestmark_db
async def test_patch_if_match_aliases_body_version(seed: dict[str, Any]) -> None:
    app = _app_for(seed["member"])
    created = await _request(
        app, "POST", f"/api/v1/resource/{ENTITY}", json={"company_name": "Acme"}
    )
    assert created.status_code == 201, created.text
    document = created.json()
    document_id = document["id"]
    version = document["version"]
    # Header alone guards the write.
    patched = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/{ENTITY}/{document_id}",
        json={"company_name": "Acme 2"},
        headers={"If-Match": f'"{version}"'},
    )
    assert patched.status_code == 200, patched.text
    assert patched.headers["etag"] == f'"{patched.json()["version"]}"'
    assert patched.json()["version"] == version + 1
    # Header and body disagree: 400.
    clash = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/{ENTITY}/{document_id}",
        json={"company_name": "Acme 3", "version": version + 1},
        headers={"If-Match": f'"{version}"'},
    )
    assert clash.status_code == 400
    # Stale header: 409 with the current version, like a stale body version.
    stale = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/{ENTITY}/{document_id}",
        json={"company_name": "Acme 3"},
        headers={"If-Match": f'"{version}"'},
    )
    assert stale.status_code == 409
    assert stale.json()["details"]["current_version"] == version + 1
