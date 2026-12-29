"""Navigation menu tests (issue #33, ARCHITECTURE.md §12).

``GET /api/v1/meta/navigation`` serves the tenant menu the web shell
renders. The shape matches ``packages/engine-web`` (`navigationEntrySchema``):
``section``/``label``/``path`` (``/app/<entity>``) plus an optional Lucide
``icon`` name — ``None`` icons are omitted, never ``null``.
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
from erp_core.db import close_pool
from erp_core.deps import RequestContext, get_request_context
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.testing import create_identity_user, delete_identity_user
from fastapi import FastAPI
from scratch import (
    disable_modules,
    drop_widget,
    enable_modules,
    ensure_widget,
)

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")

pytestmark = pytest.mark.db

COMPANY = "core.Company"
WIDGET = "t99.Widget"


async def _make_member(admin: asyncpg.Connection, tag: str, roles: list[str]) -> dict[str, Any]:
    import uuid

    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    await create_identity_user(admin, user_id, f"nav33-{tag}-{user_id.hex}@test.example")
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Nav33 {tag}",
        f"n33-{tag}-{tenant_id.hex[:12]}",
    )
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
    )
    for role in roles:
        await admin.execute(
            "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, $3)",
            uuid.uuid4(),
            tenant_id,
            role,
        )
        role_id = await admin.fetchval(
            "SELECT id FROM core.role WHERE tenant_id = $1 AND name = $2", tenant_id, role
        )
        await admin.execute(
            "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
            tenant_id,
            user_id,
            role_id,
        )
    return {"tenant_id": tenant_id, "user_id": user_id, "roles": roles}


async def _add_user(
    admin: asyncpg.Connection, tenant_id: UUID, tag: str, role: str
) -> dict[str, UUID]:
    import uuid

    user_id = uuid.uuid4()
    await create_identity_user(admin, user_id, f"nav33-{tag}-{user_id.hex}@test.example")
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
    )
    role_id = await admin.fetchval(
        "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, $3) RETURNING id",
        uuid.uuid4(),
        tenant_id,
        role,
    )
    await admin.execute(
        "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
        tenant_id,
        user_id,
        role_id,
    )
    return {"tenant_id": tenant_id, "user_id": user_id}


@pytest_asyncio.fixture
async def members() -> AsyncIterator[dict[str, Any]]:
    admin = await asyncpg.connect(ADMIN_DSN)
    await ensure_widget(admin)
    tenant = await _make_member(admin, "shop", ["Tenant Admin"])
    tenant_id = tenant["tenant_id"]
    seller = await _add_user(admin, tenant_id, "seller", "Sales User")
    visitor = await _add_user(admin, tenant_id, "visitor", "Visitor")
    await enable_modules(admin, tenant_id)
    try:
        yield {
            "tenant_id": tenant_id,
            "users": {
                "admin": {"tenant_id": tenant_id, "user_id": tenant["user_id"]},
                "seller": seller,
                "visitor": visitor,
            },
        }
    finally:
        try:
            for table in (
                "core.company",
                "t99.widget",
                "core.naming_counter",
                "events.outbox",
                "core.user_role",
                "core.role",
                "audit.change_log",
            ):
                await admin.execute(f"DELETE FROM {table} WHERE tenant_id = $1", tenant_id)
            await disable_modules(admin, tenant_id)
            for uid in (tenant["user_id"], seller["user_id"], visitor["user_id"]):
                await admin.execute('DELETE FROM core."user" WHERE id = $1', uid)
            await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
            for uid in (tenant["user_id"], seller["user_id"], visitor["user_id"]):
                await delete_identity_user(admin, uid)
        finally:
            await drop_widget(admin)
            invalidate_all_cached()
            await admin.close()


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
    yield
    await close_pool()


def _app_for(member: dict[str, UUID], roles: tuple[str, ...]) -> FastAPI:
    app = create_app()

    def _override() -> RequestContext:
        return RequestContext(
            user_id=str(member["user_id"]),
            tenant_id=str(member["tenant_id"]),
            roles=roles,
            platform_admin=False,
            principal_type="user",
            scopes=(),
        )

    app.dependency_overrides[get_request_context] = _override
    return app


async def _get(app: FastAPI, **kwargs: Any) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.get("/api/v1/meta/navigation", **kwargs)


def _assert_engine_shape(body: dict[str, Any]) -> None:
    assert isinstance(body["navigation"], list)
    assert isinstance(body["enabled_modules"], list)
    for entry in body["navigation"]:
        assert entry["section"]
        assert entry["label"]
        assert entry["path"]
        assert entry["path"].startswith("/")
        assert "icon" not in entry or isinstance(entry["icon"], str)


async def test_admin_sees_both_modules(members: dict[str, Any]) -> None:
    body = (await _get(_app_for(members["users"]["admin"], ("Tenant Admin",)))).json()
    _assert_engine_shape(body)
    assert {entry["path"] for entry in body["navigation"]} >= {
        f"/app/{COMPANY}",
        f"/app/{WIDGET}",
    }
    # The kernel is never listed: Company renders without a core entry.
    assert set(body["enabled_modules"]) >= {"t99"}
    assert "core" not in body["enabled_modules"]
    # Curated manifest entries carry sections and Lucide icons.
    by_path = {entry["path"]: entry for entry in body["navigation"]}
    assert by_path[f"/app/{COMPANY}"]["section"]
    assert by_path[f"/app/{COMPANY}"].get("icon") == "Building2"
    # Entities without a manifest entry get an automatic row (no icon).
    assert by_path[f"/app/{WIDGET}"]["section"]
    assert by_path[f"/app/{WIDGET}"].get("icon") is None


async def test_seller_sees_only_granted_module(members: dict[str, Any]) -> None:
    body = (await _get(_app_for(members["users"]["seller"], ("Sales User",)))).json()
    _assert_engine_shape(body)
    paths = {entry["path"] for entry in body["navigation"]}
    assert f"/app/{WIDGET}" in paths
    # Sales User holds no grant on core.Company: hidden, never leaked.
    assert f"/app/{COMPANY}" not in paths
    assert body["enabled_modules"] == ["t99"]


async def test_visitor_with_no_grants_gets_empty_menu(members: dict[str, Any]) -> None:
    response = await _get(_app_for(members["users"]["visitor"], ("Visitor",)))
    assert response.status_code == 200
    assert response.json()["navigation"] == []
    # The tenant's module stays mounted: it may add to pages the menu does
    # not list (issue #468).
    assert response.json()["enabled_modules"] == ["t99"]


async def test_tenant_with_no_enabled_module_sees_no_module_entries(
    members: dict[str, Any],
) -> None:
    """Strict enablement: no rows means no optional module, never "everything installed"."""
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await disable_modules(admin, members["tenant_id"])
    finally:
        await admin.close()
    response = await _get(_app_for(members["users"]["admin"], ("Tenant Admin",)))
    assert response.status_code == 200
    body = response.json()
    assert body["enabled_modules"] == []
    assert not any("t99" in str(item) for item in body["navigation"])


async def test_navigation_never_lists_child_entities(members: dict[str, Any]) -> None:
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        # A child table row exists in the catalog but must never surface: the
        # menu query filters `NOT is_child`, so it never even reaches the
        # permission check. `t99.widget` is reused as table_name because the
        # menu never touches the table itself.
        await admin.execute(
            "INSERT INTO meta.entity (key, module, table_name, label, is_child)"
            " VALUES ('t99.__NavChild', 't99', 't99.widget', 'Nav Child', TRUE)"
        )
        body = (await _get(_app_for(members["users"]["admin"], ("Tenant Admin",)))).json()
        paths = {entry["path"] for entry in body["navigation"]}
        assert "/app/t99.__NavChild" not in paths
        assert f"/app/{WIDGET}" in paths
    finally:
        await admin.execute("DELETE FROM meta.entity WHERE key = 't99.__NavChild'")
        invalidate_all_cached()
        await admin.close()


async def test_navigation_etag_round_trip(members: dict[str, Any]) -> None:
    app = _app_for(members["users"]["admin"], ("Tenant Admin",))
    first = await _get(app)
    assert first.status_code == 200
    assert first.headers.get("etag")
    cached = await _get(app, headers={"if-none-match": first.headers["etag"]})
    assert cached.status_code == 304


async def test_automatic_module_rows_use_the_module_section_and_label_catalogs(
    members: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from erp_api import navigation as nav
    from erp_core.modules.manifest import ModuleManifest

    fake = ModuleManifest(name="t99", version="1.0.0", title="Accounting")
    original_section = nav._nav_section
    original_label = nav._nav_label
    monkeypatch.setattr(nav, "_manifest_for", lambda module: fake if module == "t99" else None)

    def section(language: str, module: str, name: str) -> str:
        return "Localized section" if module == "t99" else original_section(language, module, name)

    def label(
        language: str,
        module: str,
        fallback: str,
        *,
        entity_key: str | None = None,
        path: str | None = None,
    ) -> str:
        if entity_key == WIDGET:
            return "Localized widget"
        return original_label(language, module, fallback, entity_key=entity_key, path=path)

    monkeypatch.setattr(nav, "_nav_section", section)
    monkeypatch.setattr(nav, "_nav_label", label)
    body = (
        await _get(
            _app_for(members["users"]["admin"], ("Tenant Admin",)),
            headers={"Accept-Language": "hu"},
        )
    ).json()
    by_path = {entry["path"]: entry for entry in body["navigation"]}
    assert by_path[f"/app/{WIDGET}"]["section"] == "Localized section"
    assert by_path[f"/app/{WIDGET}"]["label"] == "Localized widget"


async def test_own_page_replaces_the_automatic_row_of_its_entity(
    members: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from erp_api import navigation as nav
    from erp_core.modules.manifest import ModuleManifest, NavigationEntry

    async def paths(user: str, role: str, entity: str | None = None) -> list[str]:
        fake = ModuleManifest(
            name="t99",
            version="1.0.0",
            navigation=(NavigationEntry(label="Board", path="/t99/board", entity=entity),),
        )
        monkeypatch.setattr(nav, "_manifest_for", lambda name: fake if name == "t99" else None)
        body = (await _get(_app_for(members["users"][user], (role,)))).json()
        return [item["path"] for item in body["navigation"] if "t99" in item["path"]]

    assert await paths("seller", "Sales User") == ["/t99/board", f"/app/{WIDGET}"]
    assert await paths("seller", "Sales User", entity=WIDGET) == ["/t99/board"]
    # The page needs the same right as the list it replaces.
    assert await paths("visitor", "Visitor") == ["/t99/board"]
    assert await paths("visitor", "Visitor", entity=WIDGET) == []


def test_every_page_of_a_module_menu_has_a_hungarian_label() -> None:
    from pathlib import Path

    from erp_api.navigation import _nav_label
    from erp_core.modules.discovery import load_repo_manifests

    root = Path(__file__).resolve().parents[3]
    english = [
        (name, entry.path)
        for name, manifest in load_repo_manifests(root / "modules").items()
        for entry in manifest.navigation
        if entry.path and _nav_label("hu", name, entry.label, path=entry.path) == entry.label
    ]
    assert english == []


def test_every_emitted_navigation_section_has_a_hungarian_label() -> None:
    from pathlib import Path

    from erp_api.navigation import _nav_section
    from erp_core.definitions.loader import load_definitions, module_folders
    from erp_core.kernel.navigation import KERNEL_NAVIGATION
    from erp_core.modules.discovery import load_repo_manifests

    root = Path(__file__).resolve().parents[3]
    sections: dict[str, set[str]] = {
        "core": {str(entry.section or "Core") for entry in KERNEL_NAVIGATION}
    }
    for name, manifest in load_repo_manifests(root / "modules").items():
        title = manifest.title or name
        emitted = sections.setdefault(name, set())
        listed: set[str] = set()
        for entry in manifest.navigation:
            emitted.add(str(entry.section or title))
            if entry.entity:
                listed.add(entry.entity)
        for shipped in load_definitions(module_folders(name, root / "modules" / name)).entities:
            is_child = shipped.definition.to_json().get("is_child", False)
            if not is_child and shipped.definition.key not in listed:
                emitted.add(title)
    # CRM is an acronym, identical in Hungarian; every other heading must
    # differ from its English source text.
    allow_same = {"CRM"}
    for module, module_sections in sections.items():
        for section in module_sections:
            label = _nav_section("hu", module, section)
            assert label
            if section not in allow_same:
                assert label != section, (module, section)
