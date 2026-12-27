"""The API while the sign-in service, which has the signing keys, is away (issue #521).

No token is to blame then: a 401 would sign everybody out. Each way to check a
token answers 503, and says when to try again.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from erp_api.main import create_app
from erp_core.auth import (
    JWKS_RETRY_SECONDS,
    JwtSettings,
    JwtVerifier,
    SigningKeysUnavailable,
)
from erp_core.deps import configure_verifier

#: Tenant members, platform operators, and people who hold an invitation only.
PATHS = ("/api/v1/me", "/api/v1/platform/tenants", "/api/v1/invitations/pending")
#: Well-formed, with a key id. Nobody gets as far as its signature.
TOKEN = "eyJhbGciOiJFUzI1NiIsImtpZCI6ImsxIn0.eyJzdWIiOiJ1c2VyLTEifQ.c2ln"


@pytest.fixture(autouse=True)
def _keys_out_of_reach() -> Iterator[None]:
    async def _away() -> dict[str, Any]:
        raise SigningKeysUnavailable("no route")

    settings = JwtSettings(jwks_url="http://auth.test/jwks", audience="a", issuer="i")
    configure_verifier(JwtVerifier(settings, loader=_away))
    yield
    configure_verifier(None)


async def _get(path: str, token: str, language: str = "en") -> httpx.Response:
    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        headers = {"Authorization": f"Bearer {token}", "Accept-Language": language}
        return await client.get(path, headers=headers)


@pytest.mark.parametrize("path", PATHS)
async def test_an_outage_is_no_refused_token(path: str) -> None:
    response = await _get(path, TOKEN)

    assert response.status_code == 503, response.text
    assert response.headers["Retry-After"] == str(JWKS_RETRY_SECONDS)
    assert response.headers["Content-Type"] == "application/problem+json"
    body = response.json()
    assert (body["type"], body["retry_after"]) == ("service_unavailable", JWKS_RETRY_SECONDS)
    assert "no route" not in response.text  # The cause is for the log.


async def test_the_answer_is_in_the_readers_language() -> None:
    body = (await _get(PATHS[0], TOKEN, "hu")).json()
    assert body["title"] == "A szolgáltatás rövid ideig nem érhető el"
    assert body["detail"].startswith("A bejelentkezési szolgáltatás most nem érhető el")


@pytest.mark.parametrize("path", PATHS)
async def test_a_bad_token_stays_refused(path: str) -> None:
    assert (await _get(path, "not-a-token")).status_code == 401
