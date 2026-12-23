"""The engine's internal token-claims endpoint for the sign-in service (issue #362).

``GET /internal/v1/token-claims/{user_id}`` answers
:func:`erp_core.kernel.claims.token_claims` (its rules are tested in the
kernel suite) behind the shared ``AUTH_INTERNAL_SECRET``: refused while the
secret is unset, refused with a wrong one, never in the OpenAPI document.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import httpx
import pytest
from erp_api.internal import router
from erp_core import db
from fastapi import FastAPI

SECRET = "internal-secret-362"


@pytest.fixture
async def client(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[httpx.AsyncClient]:
    monkeypatch.setenv("AUTH_INTERNAL_SECRET", SECRET)
    app = FastAPI()
    app.include_router(router)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as http:
        yield http
    await db.close_pool()


def _path() -> str:
    return f"/internal/v1/token-claims/{uuid.uuid4()}"


async def test_claims_are_refused_while_the_secret_is_unset(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("AUTH_INTERNAL_SECRET")
    response = await client.get(_path(), headers={"Authorization": "Bearer "})
    assert response.status_code == 503


@pytest.mark.parametrize(
    "header",
    [None, "Bearer wrong", f"Basic {SECRET}", f"Bearer {SECRET}x", SECRET],
)
async def test_claims_need_the_shared_secret(client: httpx.AsyncClient, header: str | None) -> None:
    headers = {"Authorization": header} if header is not None else {}
    response = await client.get(_path(), headers=headers)
    assert response.status_code == 401


@pytest.mark.db
async def test_claims_are_served_with_the_secret(client: httpx.AsyncClient) -> None:
    response = await client.get(_path(), headers={"Authorization": f"Bearer {SECRET}"})
    assert response.status_code == 200, response.text
    # A stranger holds no membership: a token without a tenant.
    assert response.json() == {"principal_type": "user", "roles": [], "platform_admin": False}


def test_the_internal_endpoint_stays_out_of_the_openapi_document() -> None:
    app = FastAPI()
    app.include_router(router)
    assert not [path for path in app.openapi()["paths"] if path.startswith("/internal")]
