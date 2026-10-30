"""Tests for erp_core.deps: claims mapping and the FastAPI dependency."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from erp_core.auth import JwtSettings, JwtVerifier, TokenVerificationError
from erp_core.deps import (
    configure_verifier,
    get_request_context,
    request_context_from_claims,
    service_principal_context,
)
from fastapi import HTTPException, Request
from jwt_helpers import RSA_JWK, RSA_PEM, StubJwks, make_claims, sign_token


@pytest.fixture(autouse=True)
def _reset_verifier() -> Iterator[None]:
    configure_verifier(None)
    yield
    configure_verifier(None)


def _request(authorization: str | None) -> Request:
    headers = [] if authorization is None else [(b"authorization", authorization.encode())]
    return Request({"type": "http", "method": "GET", "headers": headers})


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


def test_claims_default_to_no_roles_and_no_admin_flag() -> None:
    ctx = request_context_from_claims({"sub": "user-123", "tenant_id": "tenant-abc"})

    assert ctx.roles == ()
    assert ctx.platform_admin is False


def test_non_boolean_platform_admin_is_not_granted() -> None:
    ctx = request_context_from_claims(
        {"sub": "user-123", "tenant_id": "tenant-abc", "platform_admin": "true"}
    )

    assert ctx.platform_admin is False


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


def test_service_principal_path_is_stubbed() -> None:
    with pytest.raises(NotImplementedError, match="service-principal"):
        service_principal_context({"token_type": "service", "service_id": "worker-1"})

    with pytest.raises(NotImplementedError, match="service-principal"):
        request_context_from_claims({"token_type": "service"})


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
        await get_request_context(_request(None))

    assert exc_info.value.status_code == 401


async def test_malformed_authorization_scheme_is_401() -> None:
    with pytest.raises(HTTPException) as exc_info:
        await get_request_context(_request("Token abc"))

    assert exc_info.value.status_code == 401


async def test_invalid_token_maps_to_401() -> None:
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
        await get_request_context(_request("Bearer not-a-jwt"))

    assert exc_info.value.status_code == 401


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

    ctx = await get_request_context(_request(f"Bearer {token}"))

    assert ctx.user_id == "user-123"
    assert ctx.tenant_id == "tenant-abc"
    assert ctx.roles == ("Tenant Admin",)
