"""Tests for erp_core.deps: claims mapping and the FastAPI dependency."""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator, Iterator
from typing import Any

import asyncpg
import pytest
import pytest_asyncio
from erp_core.auth import JwtSettings, JwtVerifier, TokenVerificationError
from erp_core.db import close_pool
from erp_core.deps import (
    INVALID_TOKEN_DETAIL,
    configure_verifier,
    get_request_context,
    request_context_from_claims,
)
from erp_core.testing import create_identity_user, delete_identity_user
from fastapi import HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials
from jwt_helpers import RSA_JWK, RSA_PEM, StubJwks, make_claims, sign_token


@pytest.fixture(autouse=True)
def _reset_verifier() -> Iterator[None]:
    configure_verifier(None)
    yield
    configure_verifier(None)


ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
    # get_request_context now resolves roles from the database: close the
    # process-wide pool after every test so a pool bound to one
    # function-scoped event loop never leaks into the next test.
    yield
    await close_pool()


def _request(endpoint: object = None) -> Request:
    """The request as routing leaves it, with the endpoint it matched."""
    return Request({"type": "http", "headers": [], "endpoint": endpoint})


def _credentials(scheme: str | None, token: str | None) -> HTTPAuthorizationCredentials | None:
    if scheme is None or token is None:
        return None
    return HTTPAuthorizationCredentials(scheme=scheme, credentials=token)


def test_claims_map_to_context() -> None:
    ctx = request_context_from_claims(
        {
            "sub": "user-123",
            "tenant_id": "tenant-abc",
            "roles": ["Tenant Admin", "Stock User"],
            "platform_admin": True,
        }
    )

    assert ctx.user_id == "user-123"
    assert ctx.tenant_id == "tenant-abc"
    assert ctx.roles == ("Tenant Admin", "Stock User")
    assert ctx.platform_admin is True
    assert ctx.principal_type == "user"
    assert ctx.scopes == ()


def test_claims_default_to_no_roles_and_no_admin_flag() -> None:
    ctx = request_context_from_claims({"sub": "user-123", "tenant_id": "tenant-abc"})

    assert ctx.roles == ()
    assert ctx.platform_admin is False
    assert ctx.principal_type == "user"
    assert ctx.scopes == ()


def test_exp_claim_maps_to_context() -> None:
    int_ctx = request_context_from_claims(
        {"sub": "user-123", "tenant_id": "tenant-abc", "exp": 1795984390}
    )
    assert int_ctx.exp == 1795984390.0
    float_ctx = request_context_from_claims(
        {"sub": "user-123", "tenant_id": "tenant-abc", "exp": 1795984390.5}
    )
    assert float_ctx.exp == 1795984390.5


def test_boolean_exp_is_rejected() -> None:
    ctx = request_context_from_claims({"sub": "user-123", "tenant_id": "tenant-abc", "exp": True})

    assert ctx.exp is None


def test_missing_exp_defaults_to_none() -> None:
    ctx = request_context_from_claims({"sub": "user-123", "tenant_id": "tenant-abc"})

    assert ctx.exp is None


def test_non_boolean_platform_admin_is_not_granted() -> None:
    ctx = request_context_from_claims(
        {"sub": "user-123", "tenant_id": "tenant-abc", "platform_admin": "true"}
    )

    assert ctx.platform_admin is False


def test_service_account_claims_map_to_context() -> None:
    ctx = request_context_from_claims(
        {
            "sub": "svc-remote-module",
            "tenant_id": "tenant-abc",
            "principal_type": "service",
            "secret_id": "secret-1",
            "roles": ["Tenant Admin"],
        }
    )

    assert ctx.user_id == "svc-remote-module"
    assert ctx.tenant_id == "tenant-abc"
    assert ctx.principal_type == "service"
    assert ctx.secret_id == "secret-1"
    assert ctx.roles == ()  # whatever a token says


def test_unknown_principal_type_is_rejected() -> None:
    with pytest.raises(TokenVerificationError, match="principal_type"):
        request_context_from_claims(
            {
                "sub": "user-123",
                "tenant_id": "tenant-abc",
                "principal_type": "admin",
            }
        )


@pytest.mark.parametrize("secret_id", [None, "", 7])
def test_a_service_token_must_name_its_secret(secret_id: object) -> None:
    with pytest.raises(TokenVerificationError, match="secret"):
        request_context_from_claims(
            {
                "sub": "svc",
                "tenant_id": "tenant-abc",
                "principal_type": "service",
                "secret_id": secret_id,
            }
        )


def test_missing_subject_is_rejected() -> None:
    with pytest.raises(TokenVerificationError, match="subject"):
        request_context_from_claims({"tenant_id": "tenant-abc"})


def test_missing_tenant_claim_is_rejected() -> None:
    with pytest.raises(TokenVerificationError, match="tenant"):
        request_context_from_claims({"sub": "user-123"})


def test_empty_tenant_claim_is_rejected() -> None:
    with pytest.raises(TokenVerificationError, match="tenant"):
        request_context_from_claims({"sub": "user-123", "tenant_id": ""})


def test_non_string_tenant_claim_is_rejected() -> None:
    with pytest.raises(TokenVerificationError, match="tenant"):
        request_context_from_claims({"sub": "user-123", "tenant_id": ["tenant-abc"]})


def test_malformed_roles_claim_is_rejected() -> None:
    with pytest.raises(TokenVerificationError, match="roles"):
        request_context_from_claims(
            {"sub": "user-123", "tenant_id": "tenant-abc", "roles": "Tenant Admin"}
        )


async def test_missing_bearer_token_is_401_without_touching_the_network() -> None:
    async def exploding_loader() -> dict[str, Any]:
        raise AssertionError("must not fetch keys without a token")

    configure_verifier(
        JwtVerifier(
            JwtSettings(
                jwks_url="https://unreachable.test/jwks.json",
                audience="authenticated",
                issuer="https://unreachable.test/auth/v1",
            ),
            loader=exploding_loader,
        )
    )

    with pytest.raises(HTTPException) as exc_info:
        await get_request_context(_request(), _credentials(None, None))

    assert exc_info.value.status_code == 401
    assert exc_info.value.detail == "Missing bearer token"
    assert (exc_info.value.headers or {})["WWW-Authenticate"] == "Bearer"


async def test_malformed_authorization_scheme_is_401() -> None:
    with pytest.raises(HTTPException) as exc_info:
        await get_request_context(_request(), _credentials("Token", "abc"))

    assert exc_info.value.status_code == 401
    assert exc_info.value.detail == "Missing bearer token"


async def test_invalid_token_maps_to_generic_401() -> None:
    async def empty_jwks() -> dict[str, Any]:
        return {"keys": []}

    configure_verifier(
        JwtVerifier(
            JwtSettings(
                jwks_url="https://issuer.test/jwks.json",
                audience="authenticated",
                issuer="https://issuer.test/auth/v1",
            ),
            loader=empty_jwks,
        )
    )

    with pytest.raises(HTTPException) as exc_info:
        await get_request_context(_request(), _credentials("Bearer", "not-a-jwt"))

    assert exc_info.value.status_code == 401
    assert exc_info.value.detail == INVALID_TOKEN_DETAIL
    assert (exc_info.value.headers or {})["WWW-Authenticate"] == "Bearer"


async def test_tampered_token_detail_does_not_leak_internals(
    caplog: pytest.LogCaptureFixture,
) -> None:
    stub = StubJwks()
    configure_verifier(
        JwtVerifier(
            JwtSettings(
                jwks_url="https://issuer.test/jwks.json",
                audience="authenticated",
                issuer="https://issuer.test/auth/v1",
            ),
            loader=stub,
        )
    )
    token = sign_token(make_claims(), RSA_PEM, "RS256", "test-rsa-1")
    tampered = token[:-1] + ("a" if token[-1] != "a" else "b")

    with caplog.at_level("INFO", logger="erp_core.deps"), pytest.raises(HTTPException) as exc_info:
        await get_request_context(_request(), _credentials("Bearer", tampered))

    assert exc_info.value.status_code == 401
    assert exc_info.value.detail == INVALID_TOKEN_DETAIL
    assert "Signature verification failed" not in str(exc_info.value.detail)
    assert any("rejected bearer token" in record.message for record in caplog.records)


@pytest.mark.db  # reads core.user_role through the engine pool
async def test_valid_token_builds_context() -> None:
    stub = StubJwks()
    stub.document = {"keys": [RSA_JWK]}
    configure_verifier(
        JwtVerifier(
            JwtSettings(
                jwks_url="https://issuer.test/jwks.json",
                audience="authenticated",
                issuer="https://issuer.test/auth/v1",
            ),
            loader=stub,
        )
    )
    token = sign_token(make_claims(), RSA_PEM, "RS256", "test-rsa-1")

    ctx = await get_request_context(_request(), _credentials("Bearer", token))

    assert ctx.user_id == "user-123"
    assert ctx.tenant_id == "tenant-abc"
    # No user_role rows exist for these stub ids, so the JWT hint is
    # refreshed to the truthful empty set (issue #92: the claim is a hint).
    assert ctx.roles == ()


@pytest.mark.db  # looks the account up
@pytest.mark.parametrize("ids", ["unknown", "malformed"])
async def test_a_service_token_of_no_account_is_401(ids: str) -> None:
    """A signed token is not enough: the account must exist right now."""
    stub = StubJwks()
    stub.document = {"keys": [RSA_JWK]}
    configure_verifier(
        JwtVerifier(
            JwtSettings(
                jwks_url="https://issuer.test/jwks.json",
                audience="authenticated",
                issuer="https://issuer.test/auth/v1",
            ),
            loader=stub,
        )
    )
    known = {name: str(uuid.uuid4()) for name in ("sub", "tenant_id", "secret_id")}
    claims = known if ids == "unknown" else dict.fromkeys(known, "not-an-id")
    token = sign_token(
        make_claims(principal_type="service", **claims), RSA_PEM, "RS256", "test-rsa-1"
    )

    with pytest.raises(HTTPException) as exc_info:
        await get_request_context(_request(), _credentials("Bearer", token))

    assert exc_info.value.status_code == 401
    assert exc_info.value.detail == INVALID_TOKEN_DETAIL


@pytest.mark.db  # reads core.user_role through the engine pool
async def test_stale_role_hint_is_refreshed_from_database() -> None:
    """A stale JWT roles claim does not survive contact with the database.

    The token hints at a role the user no longer holds; the context
    carries the current ``core.user_role`` names instead, so role changes
    apply to the next request without a token refresh (issue #92).
    """
    admin = await asyncpg.connect(ADMIN_DSN)
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    try:
        await create_identity_user(admin, user_id, f"res92-roles-{user_id.hex}@test.example")
        await admin.execute(
            "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
            tenant_id,
            "Res92 Roles",
            f"r92-roles-{tenant_id.hex[:12]}",
        )
        await admin.execute(
            'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)',
            user_id,
            tenant_id,
        )
        await admin.execute(
            "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, 'Tenant Admin')",
            uuid.uuid4(),
            tenant_id,
        )
        role_id = await admin.fetchval(
            "SELECT id FROM core.role WHERE tenant_id = $1 AND name = 'Tenant Admin'", tenant_id
        )
        await admin.execute(
            "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
            tenant_id,
            user_id,
            role_id,
        )
        stub = StubJwks()
        stub.document = {"keys": [RSA_JWK]}
        configure_verifier(
            JwtVerifier(
                JwtSettings(
                    jwks_url="https://issuer.test/jwks.json",
                    audience="authenticated",
                    issuer="https://issuer.test/auth/v1",
                ),
                loader=stub,
            )
        )
        token = sign_token(
            make_claims(
                sub=str(user_id),
                tenant_id=str(tenant_id),
                roles=["Stale Role"],
            ),
            RSA_PEM,
            "RS256",
            "test-rsa-1",
        )

        ctx = await get_request_context(_request(), _credentials("Bearer", token))

        assert ctx.roles == ("Tenant Admin",)
    finally:
        await admin.execute("DELETE FROM core.user_role WHERE tenant_id = $1", tenant_id)
        await admin.execute("DELETE FROM core.role WHERE tenant_id = $1", tenant_id)
        await admin.execute('DELETE FROM core."user" WHERE id = $1', user_id)
        await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
        await delete_identity_user(admin, user_id)
        await admin.close()
