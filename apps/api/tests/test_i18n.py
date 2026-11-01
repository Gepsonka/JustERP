"""API tests for kernel language support (issue #254, slice 1).

Covers the language registry endpoint, the tenant language settings,
Accept-Language problem localization with stable type codes, metadata
label resolution at the edge with per-language ETags, tenant string
overrides (write, merge, tenant isolation) and profile-language
validation against the tenant allowed set. Scratch tenants plus the
``t99.Widget`` entity keep the kernel tests free of module references.
"""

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
from erp_core.deps import RequestContext, get_request_context
from erp_core.metadata.compiler import invalidate_all_cached
from fastapi import FastAPI
from scratch import delete_widget_rows, disable_modules, drop_widget, enable_modules, ensure_widget
from test_customization import _make_member

ADMIN_DSN = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
)

pytestmark = pytest.mark.db

ENTITY = "t99.Widget"


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
    from erp_core.db import close_pool

    yield
    await close_pool()


@pytest_asyncio.fixture
async def seed() -> AsyncIterator[dict[str, Any]]:
    admin = await asyncpg.connect(ADMIN_DSN)
    await ensure_widget(admin)
    tenant_a = await _make_member(admin, "i18n-a")
    tenant_b = await _make_member(admin, "i18n-b")
    await enable_modules(admin, tenant_a["tenant_id"])
    await enable_modules(admin, tenant_b["tenant_id"])
    try:
        yield {"tenant_a": tenant_a, "tenant_b": tenant_b}
    finally:
        try:
            await admin.execute(
                "DELETE FROM meta.customization WHERE target = $1 OR target LIKE $1 || '.%'",
                ENTITY,
            )
            await admin.execute("DELETE FROM meta.customization WHERE kind = 'string_override'")
            await admin.execute(
                "UPDATE core.tenant SET default_language = 'en', allowed_languages = NULL"
                " WHERE id = $1 OR id = $2",
                tenant_a["tenant_id"],
                tenant_b["tenant_id"],
            )
            for tenant in (tenant_a, tenant_b):
                await delete_widget_rows(admin, tenant["tenant_id"])
                await admin.execute(
                    "DELETE FROM core.user_role WHERE tenant_id = $1", tenant["tenant_id"]
                )
                await admin.execute(
                    "DELETE FROM core.role WHERE tenant_id = $1", tenant["tenant_id"]
                )
                await admin.execute('DELETE FROM core."user" WHERE id = $1', tenant["user_id"])
                await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant["tenant_id"])
                await admin.execute(
                    "DELETE FROM audit.change_log WHERE tenant_id = $1", tenant["tenant_id"]
                )
            for tenant in (tenant_a, tenant_b):
                await admin.execute("DELETE FROM auth.users WHERE id = $1", tenant["user_id"])
                await disable_modules(admin, tenant["tenant_id"])
        finally:
            await drop_widget(admin)
            invalidate_all_cached()
            await admin.close()


def _ctx_for(member: dict[str, UUID], roles: tuple[str, ...] = ("Tenant Admin",)) -> RequestContext:
    return RequestContext(
        user_id=str(member["user_id"]),
        tenant_id=str(member["tenant_id"]),
        roles=roles,
        platform_admin=False,
        principal_type="user",
        scopes=(),
    )


def _app_for(member: dict[str, UUID], roles: tuple[str, ...] = ("Tenant Admin",)) -> FastAPI:
    app = create_app()

    def _override() -> RequestContext:
        return _ctx_for(member, roles)

    app.dependency_overrides[get_request_context] = _override
    return app


async def _request(app: FastAPI, method: str, path: str, **kwargs: Any) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.request(method, path, **kwargs)


async def test_languages_endpoint_lists_registry_and_resolves(
    seed: dict[str, Any],
) -> None:
    app = _app_for(seed["tenant_a"])
    response = await _request(app, "GET", "/api/v1/meta/languages")
    assert response.status_code == 200, response.text
    body = response.json()
    codes = [entry["code"] for entry in body["languages"]]
    assert codes == ["en", "es", "fr", "de", "pt-BR", "zh-Hans", "ja", "en-XA", "ar-XB"]
    german = next(entry for entry in body["languages"] if entry["code"] == "de")
    assert german["name"] == "Deutsch"
    assert german["direction"] == "ltr"
    assert (
        next(entry for entry in body["languages"] if entry["code"] == "ar-XB")["direction"] == "rtl"
    )
    assert body["default_language"] is None
    assert body["allowed_languages"] == ["en", "es", "fr", "de", "pt-BR", "zh-Hans", "ja"]
    # No user language and no tenant default: Accept-Language applies.
    assert body["current"] == "en"
    assert response.headers["content-language"] == "en"


async def test_languages_endpoint_without_accept_language_is_english(
    seed: dict[str, Any],
) -> None:
    app = _app_for(seed["tenant_a"])
    response = await _request(app, "GET", "/api/v1/meta/languages")
    assert response.json()["current"] == "en"


async def test_languages_endpoint_follows_accept_language(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    response = await _request(
        app, "GET", "/api/v1/meta/languages", headers={"Accept-Language": "de-AT,de;q=0.9"}
    )
    assert response.status_code == 200, response.text
    assert response.json()["current"] == "de"
    assert response.headers["content-language"] == "de"


async def test_tenant_language_settings_roundtrip(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    updated = await _request(
        app,
        "PATCH",
        "/api/v1/tenants/current",
        json={"default_language": "de", "allowed_languages": ["de", "en"]},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["default_language"] == "de"
    assert updated.json()["allowed_languages"] == ["de", "en"]
    current = await _request(app, "GET", "/api/v1/tenants/current")
    assert current.status_code == 200, current.text
    assert current.json()["default_language"] == "de"
    # The tenant default now wins resolution over Accept-Language.
    languages = await _request(
        app, "GET", "/api/v1/meta/languages", headers={"Accept-Language": "fr"}
    )
    assert languages.json()["current"] == "de"


async def test_tenant_language_settings_reject_bad_input(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    bad_language = await _request(
        app, "PATCH", "/api/v1/tenants/current", json={"default_language": "xx"}
    )
    assert bad_language.status_code == 400, bad_language.text
    outside_allowed = await _request(
        app,
        "PATCH",
        "/api/v1/tenants/current",
        json={"default_language": "ja", "allowed_languages": ["de"]},
    )
    assert outside_allowed.status_code == 400, outside_allowed.text
    empty = await _request(app, "PATCH", "/api/v1/tenants/current", json={})
    assert empty.status_code == 400, empty.text


async def test_tenant_language_settings_need_admin(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"], roles=("Sales User",))
    response = await _request(
        app, "PATCH", "/api/v1/tenants/current", json={"default_language": "de"}
    )
    assert response.status_code == 403, response.text


async def test_problem_responses_follow_accept_language(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    response = await _request(
        app, "GET", "/api/v1/meta/t99.Nope", headers={"Accept-Language": "de"}
    )
    assert response.status_code == 404, response.text
    body = response.json()
    assert body["type"] == "not_found"
    assert body["title"] == "Nicht gefunden"
    assert response.headers["content-language"] == "de"


async def test_field_errors_localize_with_stable_codes(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    response = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/{ENTITY}/00000000-0000-0000-0000-000000000000",
        json={},
        headers={"Accept-Language": "de"},
    )
    assert response.status_code in (400, 422), response.text
    body = response.json()
    assert body["type"] == "validation_error"
    assert body["title"] == "Ungültige Anfrage"
    assert body["errors"][0]["field"] == "version"
    assert body["errors"][0]["code"] == "required"
    assert body["errors"][0]["message"] == "Dieses Feld ist erforderlich."
    assert response.headers["content-language"] == "de"


async def test_metadata_labels_resolve_per_language(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    german = await _request(app, "GET", f"/api/v1/meta/{ENTITY}", headers={"Accept-Language": "de"})
    assert german.status_code == 200, german.text
    assert german.headers["content-language"] == "de"
    # No t99 catalog exists: the compiled source text is the default.
    fields = {item["name"]: item["label"] for item in german.json()["fields"]}
    assert fields["widget_name"] == "Widget name"
    english_etag = (await _request(app, "GET", f"/api/v1/meta/{ENTITY}")).headers["etag"]
    german_etag = german.headers["etag"]
    assert english_etag != german_etag
    cached = await _request(
        app,
        "GET",
        f"/api/v1/meta/{ENTITY}",
        headers={"If-None-Match": german_etag, "Accept-Language": "de"},
    )
    assert cached.status_code == 304, cached.text


async def test_tenant_string_override_wins_for_one_tenant(seed: dict[str, Any]) -> None:
    app_a = _app_for(seed["tenant_a"])
    created = await _request(
        app_a,
        "POST",
        "/api/v1/meta/string-overrides",
        json={
            "target": f"{ENTITY}.fields.widget_name.label",
            "language": "de",
            "value": "Mandantenname",
        },
    )
    assert created.status_code == 201, created.text
    german = await _request(
        app_a, "GET", f"/api/v1/meta/{ENTITY}", headers={"Accept-Language": "de"}
    )
    fields = {item["name"]: item["label"] for item in german.json()["fields"]}
    assert fields["widget_name"] == "Mandantenname"
    # The same language without an override still shows the source text…
    english_view = await _request(app_a, "GET", f"/api/v1/meta/{ENTITY}")
    en_fields = {item["name"]: item["label"] for item in english_view.json()["fields"]}
    assert en_fields["widget_name"] == "Widget name"
    # …and the other tenant is unaffected (isolation).
    app_b = _app_for(seed["tenant_b"])
    other = await _request(
        app_b, "GET", f"/api/v1/meta/{ENTITY}", headers={"Accept-Language": "de"}
    )
    other_fields = {item["name"]: item["label"] for item in other.json()["fields"]}
    assert other_fields["widget_name"] == "Widget name"


async def test_tenant_overrides_custom_field_label_per_language(
    seed: dict[str, Any],
) -> None:
    app = _app_for(seed["tenant_a"])
    created = await _request(
        app,
        "POST",
        f"/api/v1/meta/{ENTITY}/custom-fields",
        json={"name": "x_note", "type": "data", "label": "Note"},
    )
    assert created.status_code == 201, created.text
    override = await _request(
        app,
        "POST",
        "/api/v1/meta/string-overrides",
        json={
            "target": f"{ENTITY}.fields.x_note.label",
            "language": "de",
            "value": "Notiz",
        },
    )
    assert override.status_code == 201, override.text
    german = await _request(app, "GET", f"/api/v1/meta/{ENTITY}", headers={"Accept-Language": "de"})
    labels = {item["name"]: item["label"] for item in german.json()["fields"]}
    assert labels["x_note"] == "Notiz"
    english = await _request(app, "GET", f"/api/v1/meta/{ENTITY}")
    en_labels = {item["name"]: item["label"] for item in english.json()["fields"]}
    assert en_labels["x_note"] == "Note"
    # The other tenant keeps the source label (isolation).
    app_b = _app_for(seed["tenant_b"])
    other = await _request(
        app_b, "GET", f"/api/v1/meta/{ENTITY}", headers={"Accept-Language": "de"}
    )
    other_labels = {item["name"]: item["label"] for item in other.json()["fields"]}
    assert "x_note" not in other_labels


async def test_tenant_can_override_any_catalog_string(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    created = await _request(
        app,
        "POST",
        "/api/v1/meta/string-overrides",
        json={"target": "shell.nav.home", "language": "de", "value": "Startseite (Firma)"},
    )
    assert created.status_code == 201, created.text
    strings = await _request(app, "GET", "/api/v1/meta/strings?language=de")
    assert strings.status_code == 200, strings.text
    assert strings.json()["strings"]["shell.nav.home"] == "Startseite (Firma)"
    assert strings.headers["content-language"] == "de"
    # Non-admin members read the merge but cannot write it.
    reader = _app_for(seed["tenant_a"], roles=("Sales User",))
    assert (await _request(reader, "GET", "/api/v1/meta/strings?language=de")).status_code == 200
    refused = await _request(
        reader,
        "POST",
        "/api/v1/meta/string-overrides",
        json={"target": "shell.nav.home", "language": "de", "value": "X"},
    )
    assert refused.status_code == 403, refused.text


async def test_profile_language_validated_against_allowed(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    restricted = await _request(
        app,
        "PATCH",
        "/api/v1/tenants/current",
        json={"default_language": "de", "allowed_languages": ["de"]},
    )
    assert restricted.status_code == 200, restricted.text
    # Regional variants pass through their base language.
    variant = await _request(app, "PATCH", "/api/v1/profile", json={"language": "de-AT"})
    assert variant.status_code == 200, variant.text
    assert variant.json()["language"] == "de-AT"
    # Anything outside the allowed set is rejected, pseudo-locales too
    # unless the tenant explicitly allows them.
    assert (
        await _request(app, "PATCH", "/api/v1/profile", json={"language": "fr"})
    ).status_code == 400
    assert (
        await _request(app, "PATCH", "/api/v1/profile", json={"language": "en-XA"})
    ).status_code == 400


async def test_base_language_falls_back_to_english_profile(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    # A stored regional variant resolves through its base language.
    variant = await _request(app, "PATCH", "/api/v1/profile", json={"language": "de-AT"})
    assert variant.status_code == 200, variant.text
    languages = await _request(app, "GET", "/api/v1/meta/languages")
    assert languages.json()["current"] == "de"
