"""Tests for erp_core.deps: claims mapping and the FastAPI dependency."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from erp_core.auth import JwtSettings, JwtVerifier, TokenVerificationError
from erp_core.deps import (
    INVALID_TOKEN_DETAIL,
    configure_verifier,
    get_request_context,
    request_context_from_claims,
)
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from jwt_helpers import RSA_JWK, RSA_PEM, StubJwks, make_claims, sign_token


@pytest.fixture(autouse=True)
def _reset_verifier() -> Iterator[None]:
    configure_verifier(None)
    yield
    configure_verifier(None)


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
            "scopes": ["stock.read", "stock.write"],
        }
    )

    assert ctx.user_id == "svc-remote-module"
    assert ctx.tenant_id == "tenant-abc"
    assert ctx.principal_type == "service"
    assert ctx.scopes == ("stock.read", "stock.write")


def test_unknown_principal_type_is_rejected() -> None:
    with pytest.raises(TokenVerificationError, match="principal_type"):
        request_context_from_claims(
            {
                "sub": "user-123",
                "tenant_id": "tenant-abc",
                "principal_type": "admin",
            }
        )


def test_malformed_scopes_claim_is_rejected() -> None:
    with pytest.raises(TokenVerificationError, match="scopes"):
        request_context_from_claims(
            {"sub": "user-123", "tenant_id": "tenant-abc", "scopes": "stock.read"}
        )


def test_non_string_scopes_are_rejected() -> None:
    with pytest.raises(TokenVerificationError, match="scopes"):
        request_context_from_claims(
            {
                "sub": "user-123",
                "tenant_id": "tenant-abc",
                "scopes": ["stock.read", 42],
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
        await get_request_context(_credentials(None, None))

    assert exc_info.value.status_code == 401
    assert exc_info.value.detail == "Missing bearer token"
    assert (exc_info.value.headers or {})["WWW-Authenticate"] == "Bearer"


async def test_malformed_authorization_scheme_is_401() -> None:
    with pytest.raises(HTTPException) as exc_info:
        await get_request_context(_credentials("Token", "abc"))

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
        await get_request_context(_credentials("Bearer", "not-a-jwt"))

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
        await get_request_context(_credentials("Bearer", tampered))

    assert exc_info.value.status_code == 401
    assert exc_info.value.detail == INVALID_TOKEN_DETAIL
    assert "Signature verification failed" not in str(exc_info.value.detail)
    assert any("rejected bearer token" in record.message for record in caplog.records)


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

    ctx = await get_request_context(_credentials("Bearer", token))

    assert ctx.user_id == "user-123"
    assert ctx.tenant_id == "tenant-abc"
    assert ctx.roles == ("Tenant Admin",)


async def test_valid_service_token_builds_service_context() -> None:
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
            sub="svc-remote-module",
            principal_type="service",
            scopes=["stock.read"],
        ),
        RSA_PEM,
        "RS256",
        "test-rsa-1",
    )

    ctx = await get_request_context(_credentials("Bearer", token))

    assert ctx.user_id == "svc-remote-module"
    assert ctx.principal_type == "service"
    assert ctx.scopes == ("stock.read",)
