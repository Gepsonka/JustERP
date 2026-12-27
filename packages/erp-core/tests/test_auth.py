"""Tests for erp_core.auth: JWKS verification with a stubbed key server."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import jwt
import pytest
from erp_core import auth
from erp_core.auth import (
    JWKS_CACHE_TTL_SECONDS,
    JWKS_MAX_AGE_SECONDS,
    JWKS_RETRY_SECONDS,
    JwtSettings,
    JwtVerifier,
    SigningKeysUnavailable,
    TokenVerificationError,
)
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
        raise SigningKeysUnavailable("no route")

    verifier = JwtVerifier(make_verifier(StubJwks())[0].settings, loader=unreachable)
    token = sign_token(make_claims(), RSA_PEM, "RS256", "test-rsa-1")

    async def refuse() -> None:
        with pytest.raises(SigningKeysUnavailable):
            await verifier.verify_token(token)

    monkeypatch.setattr(auth, "JWKS_RETRY_SECONDS", 0)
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


class KeyService(StubJwks):
    """A sign-in service that can be away, on a clock that the test moves."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        super().__init__()
        self.away = False
        self.answering = asyncio.Event()
        self.answering.set()
        self.now = 1000.0
        monkeypatch.setattr("erp_core.auth.time.monotonic", lambda: self.now)

    async def __call__(self) -> dict[str, Any]:
        self.calls += 1
        await self.answering.wait()
        if self.away:
            raise SigningKeysUnavailable("no route")
        return self.document


RSA_1 = ("RS256", "test-rsa-1")
RSA_2 = ("RS256", "test-rsa-2")


@pytest.fixture
def service(monkeypatch: pytest.MonkeyPatch) -> KeyService:
    return KeyService(monkeypatch)


async def test_a_key_service_that_is_away_blames_no_token(service: KeyService) -> None:
    service.away = True
    verifier, _ = make_verifier(service)

    with pytest.raises(SigningKeysUnavailable) as caught:
        await verifier.verify_token(sign_token(make_claims(), RSA_PEM, *RSA_1))

    assert not isinstance(caught.value, TokenVerificationError)
    assert caught.value.retry_after == JWKS_RETRY_SECONDS


def _asking(monkeypatch: pytest.MonkeyPatch, answer: Callable[[], httpx.Response]) -> JwtVerifier:
    """A verifier that really fetches the keys, and gets ``answer``."""
    transport = httpx.MockTransport(lambda _request: answer())
    client = httpx.AsyncClient
    monkeypatch.setattr("erp_core.auth.httpx.AsyncClient", lambda **_: client(transport=transport))
    return JwtVerifier(make_verifier(StubJwks())[0].settings)


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(502),
        httpx.Response(200, text="<html>"),
        httpx.Response(200, json=[]),
        httpx.Response(200, json={"message": "hello"}),
        httpx.Response(200, json={"keys": []}),
        httpx.Response(200, json={"keys": [{**RSA_JWK, "e": None}, {**EC_JWK, "x": "!"}, "key"]}),
        httpx.Response(200, text='{"keys": ' + "[" * 100_000 + "]" * 100_000 + "}"),
    ],
)
async def test_a_useless_answer_is_no_answer(
    monkeypatch: pytest.MonkeyPatch, answer: httpx.Response
) -> None:
    with pytest.raises(SigningKeysUnavailable):
        await _asking(monkeypatch, lambda: answer).verify_token(
            sign_token(make_claims(), RSA_PEM, *RSA_1)
        )


async def test_an_answer_that_trickles_in_is_given_up(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every single read is quick here; the limit is on the whole fetch."""

    async def trickle() -> AsyncIterator[bytes]:
        while True:
            yield b" "
            await asyncio.sleep(0.01)

    monkeypatch.setattr(auth, "JWKS_FETCH_TIMEOUT_SECONDS", 0.05)
    verifier = _asking(monkeypatch, lambda: httpx.Response(200, content=trickle()))
    async with asyncio.timeout(5):
        with pytest.raises(SigningKeysUnavailable):
            await verifier.verify_token(sign_token(make_claims(), RSA_PEM, *RSA_1))


async def test_a_broken_key_does_not_spoil_the_others() -> None:
    stub = StubJwks()
    stub.document = {"keys": [{**RSA_JWK_2, "e": None}, RSA_JWK]}
    verifier, _ = make_verifier(stub)
    assert await verifier.verify_token(sign_token(make_claims(), RSA_PEM, *RSA_1))
    with pytest.raises(TokenVerificationError, match="unknown signing key"):
        await verifier.verify_token(sign_token(make_claims(), RSA_PEM_2, *RSA_2))


@pytest.mark.parametrize("document", [{}, {"keys": []}, {"keys": [{**RSA_JWK, "n": None}]}])
async def test_an_answer_without_a_usable_key_leaves_the_known_ones(
    service: KeyService, document: dict[str, Any]
) -> None:
    verifier, _ = make_verifier(service)
    token = sign_token(make_claims(), RSA_PEM, *RSA_1)
    await verifier.verify_token(token)
    service.document = document
    service.now += JWKS_CACHE_TTL_SECONDS
    assert (await verifier.verify_token(token))["sub"] == "user-123"
    assert service.calls == 2


async def test_known_keys_outlive_a_short_outage(service: KeyService) -> None:
    verifier, _ = make_verifier(service)
    token = sign_token(make_claims(), RSA_PEM, *RSA_1)
    await verifier.verify_token(token)
    service.away = True

    service.now += JWKS_MAX_AGE_SECONDS - 1
    assert (await verifier.verify_token(token))["sub"] == "user-123"
    # A token that is really bad stays refused, and is not called an outage.
    with pytest.raises(TokenVerificationError):
        await verifier.verify_token(sign_token(make_claims(), RSA_PEM_2, *RSA_1))

    service.now += 1
    with pytest.raises(SigningKeysUnavailable):
        await verifier.verify_token(token)


def test_known_keys_are_used_no_longer_than_a_token_lives() -> None:
    """Longer would only help whoever holds a stolen key that was withdrawn."""
    sidecar = Path(__file__).parents[3] / "apps/auth/src/auth.ts"
    assert 'ACCESS_TOKEN_LIFETIME = "1h"' in sidecar.read_text(encoding="utf-8")
    assert timedelta(seconds=JWKS_MAX_AGE_SECONDS) == timedelta(hours=1)


async def test_an_unknown_key_is_never_accepted_in_an_outage(service: KeyService) -> None:
    verifier, _ = make_verifier(service)
    await verifier.verify_token(sign_token(make_claims(), RSA_PEM, *RSA_1))
    service.away = True

    # It may be a new key: only the service can tell, so ask again later.
    with pytest.raises(SigningKeysUnavailable):
        await verifier.verify_token(sign_token(make_claims(), RSA_PEM_2, *RSA_2))


async def test_a_withdrawn_key_is_refused_once_the_service_says_so(service: KeyService) -> None:
    verifier, _ = make_verifier(service)
    token = sign_token(make_claims(), RSA_PEM, *RSA_1)
    await verifier.verify_token(token)
    service.document = {"keys": [RSA_JWK_2]}

    service.now += JWKS_CACHE_TTL_SECONDS
    with pytest.raises(TokenVerificationError, match="unknown signing key"):
        await verifier.verify_token(token)


async def test_an_outage_is_asked_about_only_once_in_a_while(service: KeyService) -> None:
    verifier, _ = make_verifier(service)
    token = sign_token(make_claims(), RSA_PEM, *RSA_1)
    service.away = True

    for _ in range(3):
        with pytest.raises(SigningKeysUnavailable):
            await verifier.verify_token(token)
    assert service.calls == 1

    service.away = False
    service.now += JWKS_RETRY_SECONDS
    await verifier.verify_token(token)
    assert service.calls == 2


async def _started(service: KeyService, calls: int) -> None:
    """Let every request run until it waits."""
    for _ in range(20):
        await asyncio.sleep(0)
    assert service.calls == calls


async def test_requests_share_one_fetch(service: KeyService) -> None:
    verifier, _ = make_verifier(service)
    service.answering.clear()
    good = [verifier.verify_token(sign_token(make_claims(), RSA_PEM, *RSA_1)) for _ in range(5)]
    bad = [verifier.verify_token(sign_token(make_claims(), RSA_PEM_2, *RSA_2)) for _ in range(5)]
    waiting = asyncio.gather(*good, *bad, return_exceptions=True)
    await _started(service, calls=1)

    service.answering.set()
    results = await waiting

    assert all(isinstance(result, dict) for result in results[:5])
    assert all(isinstance(result, TokenVerificationError) for result in results[5:])
    # The first answer may have been on its way before a new key was made, so
    # the unknown ones ask once more, together.
    assert service.calls == 2


async def test_a_slow_service_does_not_hold_up_known_keys(service: KeyService) -> None:
    verifier, _ = make_verifier(service)
    token = sign_token(make_claims(), RSA_PEM, *RSA_1)
    await verifier.verify_token(token)
    service.answering.clear()

    service.now += JWKS_CACHE_TTL_SECONDS
    asking = asyncio.create_task(verifier.verify_token(token))
    await _started(service, calls=2)
    other = asyncio.create_task(verifier.verify_token(token))
    await _started(service, calls=2)
    assert other.done()

    service.answering.set()
    await asking
    assert service.calls == 2
