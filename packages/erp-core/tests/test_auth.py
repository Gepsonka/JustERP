"""Tests for erp_core.auth: JWKS verification with a stubbed key server."""

from __future__ import annotations

import logging
import time
from typing import Any

import jwt
import pytest
from erp_core import auth
from erp_core.auth import JwtSettings, JwtVerifier, TokenVerificationError
from jwt_helpers import (
    EC_JWK,
    EC_PEM,
    RSA_JWK,
    RSA_JWK_2,
    RSA_PEM,
    RSA_PEM_2,
    StubJwks,
    make_claims,
    make_verifier,
    sign_token,
)


async def test_valid_token_returns_claims() -> None:
    stub = StubJwks()
    verifier, _ = make_verifier(stub)
    token = sign_token(make_claims(), RSA_PEM, "RS256", "test-rsa-1")

    claims = await verifier.verify_token(token)

    assert claims["sub"] == "user-123"
    assert claims["tenant_id"] == "tenant-abc"
    assert claims["roles"] == ["Tenant Admin"]
    assert stub.calls == 1


async def test_es256_token_is_accepted() -> None:
    stub = StubJwks()
    stub.document = {"keys": [EC_JWK]}
    verifier, _ = make_verifier(stub)
    token = sign_token(make_claims(), EC_PEM, "ES256", "test-ec-1")

    claims = await verifier.verify_token(token)

    assert claims["sub"] == "user-123"


def test_incomplete_settings_are_rejected_with_a_clear_error() -> None:
    stub = StubJwks()
    settings = JwtSettings(jwks_url="", audience="", issuer="")

    with pytest.raises(ValueError, match="JWT_JWKS_URL, JWT_AUD and JWT_ISS"):
        JwtVerifier(settings, loader=stub)


async def test_expired_token_is_rejected() -> None:
    verifier, _ = make_verifier(StubJwks())
    token = sign_token(make_claims(exp=int(time.time()) - 60), RSA_PEM, "RS256", "test-rsa-1")

    with pytest.raises(TokenVerificationError):
        await verifier.verify_token(token)


async def test_wrong_audience_is_rejected() -> None:
    verifier, _ = make_verifier(StubJwks())
    token = sign_token(make_claims(aud="someone-else"), RSA_PEM, "RS256", "test-rsa-1")

    with pytest.raises(TokenVerificationError):
        await verifier.verify_token(token)


async def test_wrong_issuer_is_rejected() -> None:
    verifier, _ = make_verifier(StubJwks())
    token = sign_token(
        make_claims(iss="https://evil.test/auth/v1"),
        RSA_PEM,
        "RS256",
        "test-rsa-1",
    )

    with pytest.raises(TokenVerificationError):
        await verifier.verify_token(token)


async def test_tampered_signature_is_rejected() -> None:
    verifier, _ = make_verifier(StubJwks())
    token = sign_token(make_claims(), RSA_PEM, "RS256", "test-rsa-1")
    tampered = token[:-1] + ("a" if token[-1] != "a" else "b")

    with pytest.raises(TokenVerificationError):
        await verifier.verify_token(tampered)


async def test_none_algorithm_is_rejected() -> None:
    verifier, _ = make_verifier(StubJwks())
    token = jwt.encode(make_claims(), "", algorithm="none")

    with pytest.raises(TokenVerificationError, match="unsupported signing algorithm"):
        await verifier.verify_token(token)


async def test_hs256_is_rejected() -> None:
    verifier, _ = make_verifier(StubJwks())
    token = jwt.encode(make_claims(), "a-shared-secret-of-sufficient-length", algorithm="HS256")

    with pytest.raises(TokenVerificationError, match="unsupported signing algorithm"):
        await verifier.verify_token(token)


async def test_malformed_token_is_rejected() -> None:
    verifier, _ = make_verifier(StubJwks())

    with pytest.raises(TokenVerificationError):
        await verifier.verify_token("not-a-jwt")


async def test_missing_kid_is_rejected() -> None:
    verifier, _ = make_verifier(StubJwks())
    token = sign_token(make_claims(), RSA_PEM, "RS256", None)

    with pytest.raises(TokenVerificationError, match="missing a key id"):
        await verifier.verify_token(token)


async def test_unknown_kid_is_rejected() -> None:
    verifier, _ = make_verifier(StubJwks())
    token = sign_token(make_claims(), RSA_PEM_2, "RS256", "test-rsa-2")

    with pytest.raises(TokenVerificationError, match="unknown signing key"):
        await verifier.verify_token(token)


async def test_missing_signing_keys_are_reported_once_in_a_while(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def unreachable() -> dict[str, Any]:
        raise TokenVerificationError("unable to retrieve signing keys: no route")

    verifier = JwtVerifier(make_verifier(StubJwks())[0].settings, loader=unreachable)
    token = sign_token(make_claims(), RSA_PEM, "RS256", "test-rsa-1")

    async def refuse() -> None:
        with pytest.raises(TokenVerificationError):
            await verifier.verify_token(token)

    await refuse()
    await refuse()
    (warning,) = caplog.records
    assert warning.levelno == logging.WARNING
    assert "no route" in warning.getMessage()

    monkeypatch.setattr(auth, "JWKS_WARNING_SECONDS", 0.0)
    await refuse()
    assert len(caplog.records) == 2


async def test_signing_keys_are_cached() -> None:
    stub = StubJwks()
    verifier, _ = make_verifier(stub)
    token = sign_token(make_claims(), RSA_PEM, "RS256", "test-rsa-1")

    await verifier.verify_token(token)
    await verifier.verify_token(token)

    assert stub.calls == 1


async def test_key_rotation_triggers_refetch() -> None:
    stub = StubJwks()
    verifier, _ = make_verifier(stub)
    first = sign_token(make_claims(), RSA_PEM, "RS256", "test-rsa-1")
    await verifier.verify_token(first)
    assert stub.calls == 1

    # The issuer rotates keys: the document now also carries the second key.
    stub.document = {"keys": [RSA_JWK, RSA_JWK_2]}
    rotated = sign_token(make_claims(), RSA_PEM_2, "RS256", "test-rsa-2")

    claims = await verifier.verify_token(rotated)

    assert claims["sub"] == "user-123"
    assert stub.calls == 2
