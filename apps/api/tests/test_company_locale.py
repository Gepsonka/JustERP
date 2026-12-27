"""Company country/language/currency API behavior (issue #64)."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import asyncpg
import httpx
import pytest
import pytest_asyncio
from erp_api.main import create_app
from erp_core.db import close_pool
from erp_core.deps import RequestContext, get_request_context
from erp_core.testing import delete_identity_user
from fastapi import FastAPI
from test_customization import _make_member

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")

pytestmark = pytest.mark.db
ENTITY = "core.Company"


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
    yield
    await close_pool()


@pytest_asyncio.fixture
async def tenants() -> AsyncIterator[dict[str, Any]]:
    admin = await asyncpg.connect(ADMIN_DSN)
    enabled = await _make_member(admin, "loc-enabled")
    disabled = await _make_member(admin, "loc-disabled")
    await admin.execute(
        "INSERT INTO meta.tenant_module (tenant_id, module, state)"
        " VALUES ($1, 'tax_hu', 'enabled') ON CONFLICT DO NOTHING",
        enabled["tenant_id"],
    )
    try:
        yield {"enabled": enabled, "disabled": disabled}
    finally:
        try:
            for member in (enabled, disabled):
                await admin.execute(
                    "DELETE FROM core.company WHERE tenant_id = $1", member["tenant_id"]
                )
                await admin.execute(
                    "DELETE FROM meta.tenant_module WHERE tenant_id = $1", member["tenant_id"]
                )
                await admin.execute(
                    "DELETE FROM core.user_role WHERE tenant_id = $1", member["tenant_id"]
                )
                await admin.execute(
                    "DELETE FROM core.role WHERE tenant_id = $1", member["tenant_id"]
                )
                await admin.execute('DELETE FROM core."user" WHERE id = $1', member["user_id"])
                await admin.execute("DELETE FROM core.tenant WHERE id = $1", member["tenant_id"])
                await delete_identity_user(admin, member["user_id"])
        finally:
            await admin.close()


def _app_for(member: dict[str, UUID], role: str = "Tenant Admin") -> FastAPI:
    app = create_app()

    def _override() -> RequestContext:
        return RequestContext(
            user_id=str(member["user_id"]),
            tenant_id=str(member["tenant_id"]),
            roles=(role,),
            platform_admin=False,
            principal_type="user",
            scopes=(),
        )

    app.dependency_overrides[get_request_context] = _override
    return app


async def _request(app: FastAPI, method: str, path: str, **kwargs: Any) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.request(method, path, **kwargs)


async def test_blank_values_are_normalized_and_pack_defaults_fill(
    tenants: dict[str, Any],
) -> None:
    app = _app_for(tenants["enabled"])
    created = await _request(
        app,
        "POST",
        f"/api/v1/resource/{ENTITY}",
        json={"company_name": "Acme Kft", "country": "hu", "language": "", "currency": ""},
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["country"] == "HU"
    assert body["language"] == "hu"
    assert body["currency"] == "HUF"
    patched = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/{ENTITY}/{body['id']}",
        json={"version": body["version"], "language": "hu-HU", "currency": "huf"},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["language"] == "hu"
    assert patched.json()["currency"] == "HUF"
    cleared = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/{ENTITY}/{body['id']}",
        json={"version": patched.json()["version"], "language": "", "currency": ""},
    )
    assert cleared.status_code == 200, cleared.text
    # Blank means no opinion; the enabled pack fills it again.
    assert cleared.json()["language"] == "hu"
    assert cleared.json()["currency"] == "HUF"


async def test_missing_details_are_hints_and_no_errors(tenants: dict[str, Any]) -> None:
    app = _app_for(tenants["enabled"])
    created = await _request(
        app,
        "POST",
        f"/api/v1/resource/{ENTITY}",
        json={"company_name": "Acme Kft", "country": "HU", "tax_id": "123"},
    )
    assert created.status_code == 201, created.text
    hints_path = f"/api/v1/companies/{created.json()['id']}/hints"
    hints = await _request(app, "GET", hints_path)
    assert [hint["code"] for hint in hints.json()["hints"]] == [
        "company.hint.address_missing",
        "company.hint.tax_id_shape",
    ]
    assert hints.json()["hints"][1]["params"]["value"] == "123"
    completed = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/{ENTITY}/{created.json()['id']}",
        json={
            "version": 1,
            "address_line1": "Fő utca 1.",
            "city": "Budapest",
            "tax_id": "10773381-2-44",
        },
    )
    assert completed.status_code == 200, completed.text
    assert (await _request(app, "GET", hints_path)).json() == {"hints": []}

    other = await _request(_app_for(tenants["disabled"]), "GET", hints_path)
    visitor = await _request(_app_for(tenants["enabled"], "Visitor"), "GET", hints_path)
    assert other.status_code == 404
    assert visitor.status_code == 403


async def test_disabled_pack_leaves_blanks_null(tenants: dict[str, Any]) -> None:
    app = _app_for(tenants["disabled"])
    created = await _request(
        app,
        "POST",
        f"/api/v1/resource/{ENTITY}",
        json={"company_name": "Other Kft", "country": "HU", "language": "", "currency": ""},
    )
    assert created.status_code == 201, created.text
    assert created.json()["language"] is None
    assert created.json()["currency"] is None


@pytest.mark.parametrize(
    ("field", "value", "code", "message"),
    [
        (
            "country",
            "H",
            "invalid_company_country",
            "The country must be a two-letter ISO code (for example HU).",
        ),
        (
            "language",
            "xx",
            "invalid_company_language",
            "The language is not supported.",
        ),
        (
            "currency",
            "US",
            "invalid_company_currency",
            "The currency must be a three-letter ISO code (for example HUF).",
        ),
    ],
)
async def test_invalid_values_name_the_field_and_specific_message(
    tenants: dict[str, Any], field: str, value: str, code: str, message: str
) -> None:
    app = _app_for(tenants["enabled"])
    values = {"company_name": "Bad Kft", field: value}
    response = await _request(app, "POST", f"/api/v1/resource/{ENTITY}", json=values)
    assert response.status_code == 400, response.text
    error = next(item for item in response.json()["errors"] if item["field"] == field)
    assert error["code"] == code
    assert error["message"] == message
    assert response.json()["detail"] != "This value is not valid."
