"""Shared JWT test helpers: generated keys and an in-memory JWKS stub.

Imported by ``test_auth.py`` and ``test_deps.py``. Nothing here touches the
network. (Named ``jwt_helpers`` so pytest does not collect it as a test
module.)
"""

from __future__ import annotations

import base64
import time
from typing import Any

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from erp_core.auth import JwtSettings, JwtVerifier

AUD = "authenticated"
ISS = "https://issuer.test/auth/v1"
JWKS_URL = "https://issuer.test/.well-known/jwks.json"


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _rsa_keypair(kid: str) -> tuple[str, dict[str, Any]]:
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    numbers = private.public_key().public_numbers()
    n = numbers.n.to_bytes((numbers.n.bit_length() + 7) // 8, "big")
    e = numbers.e.to_bytes((numbers.e.bit_length() + 7) // 8, "big")
    jwk = {
        "kty": "RSA",
        "kid": kid,
        "use": "sig",
        "alg": "RS256",
        "n": _b64url(n),
        "e": _b64url(e),
    }
    pem = private.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode("ascii")
    return pem, jwk


def _ec_keypair(kid: str) -> tuple[str, dict[str, Any]]:
    private = ec.generate_private_key(ec.SECP256R1())
    numbers = private.public_key().public_numbers()
    size = (private.key_size + 7) // 8
    jwk = {
        "kty": "EC",
        "kid": kid,
        "use": "sig",
        "alg": "ES256",
        "crv": "P-256",
        "x": _b64url(numbers.x.to_bytes(size, "big")),
        "y": _b64url(numbers.y.to_bytes(size, "big")),
    }
    pem = private.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode("ascii")
    return pem, jwk


RSA_PEM, RSA_JWK = _rsa_keypair("test-rsa-1")
RSA_PEM_2, RSA_JWK_2 = _rsa_keypair("test-rsa-2")
EC_PEM, EC_JWK = _ec_keypair("test-ec-1")


def make_claims(**overrides: Any) -> dict[str, Any]:
    """Claim set shaped like the auth sidecar's tokens (:mod:`erp_core.kernel.claims`)."""
    now = int(time.time())
    base: dict[str, Any] = {
        "sub": "user-123",
        "tenant_id": "tenant-abc",
        "roles": ["Tenant Admin"],
        "iat": now,
        "exp": now + 300,
        "aud": AUD,
        "iss": ISS,
    }
    base.update(overrides)
    return base


def sign_token(payload: dict[str, Any], key: str, alg: str, kid: str | None) -> str:
    headers = {"kid": kid} if kid is not None else None
    token: str = jwt.encode(payload, key, algorithm=alg, headers=headers)
    return token


class StubJwks:
    """In-memory JWKS endpoint: counts fetches, serves the current document."""

    def __init__(self) -> None:
        self.document: dict[str, Any] = {"keys": [RSA_JWK]}
        self.calls = 0

    async def __call__(self) -> dict[str, Any]:
        self.calls += 1
        return self.document


def make_verifier(
    loader: StubJwks, *, aud: str = AUD, iss: str = ISS
) -> tuple[JwtVerifier, StubJwks]:
    settings = JwtSettings(jwks_url=JWKS_URL, audience=aud, issuer=iss)
    return JwtVerifier(settings, loader=loader), loader
