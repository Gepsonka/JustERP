"""Runtime frontend bundle serving and listing (issue #67, §17.5 Phase 2).

``GET /api/v1/frontend-modules/{module}/{version}/{path}`` serves
validated bundle files as public immutable static code (installed
modules only); ``GET /api/v1/meta/frontend-modules`` lists the enabled
runtime modules for the caller's tenant (disabled modules never
appear). Both ride on the ``t99`` scratch module so no business module
is ever required.
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import UUID

import asyncpg
import httpx
import pytest
import pytest_asyncio
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from erp_api.frontend_modules import invalidate_bundle_index
from erp_api.main import create_app
from erp_core.db import close_pool
from erp_core.deps import RequestContext, get_request_context
from erp_core.frontend import (
    bundle_store_dir,
    delete_bundle_row,
    install_bundle_from_dir,
    parse_bundle_manifest,
    remove_bundle_files,
    sha384_sri,
    sign_entry_bytes,
    upsert_bundle_row,
)
from erp_core.testing import create_identity_user, delete_identity_user
from fastapi import FastAPI

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")

pytestmark = pytest.mark.db

MODULE = "t99"
VERSION = "0.1.0"
ENTRY = "index.js"
ENTRY_BODY = b"export default {name: 't99'};"
ENTRY_SRI = sha384_sri(ENTRY_BODY)
#: The list's answer for a signed bundle, which the shell's tests read (#637).
ANSWER = Path(__file__).parents[3] / "packages/engine-web/tests/frontendModulesAnswer.json"


def _manifest() -> dict[str, Any]:
    return {
        "name": MODULE,
        "version": VERSION,
        "entry": ENTRY,
        "files": [{"path": ENTRY, "sha384": ENTRY_SRI, "size": len(ENTRY_BODY)}],
        "depends": ["core"],
        "platform": ">=0.1",
        "shared": {"react": "19.0.0"},
        "navigation": [{"section": "Extras", "label": "T99 Board", "path": "/t99"}],
    }


@pytest_asyncio.fixture
async def bundle_env(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[dict[str, Any]]:
    """Validated bundle in an isolated store, installed for one tenant."""
    invalidate_bundle_index()
    store = tmp_path_factory.mktemp("frontend-bundles")
    source = tmp_path_factory.mktemp("frontend-source")
    (source / "bundle.json").write_text(json.dumps(_manifest()), encoding="utf-8")
    (source / ENTRY).write_bytes(ENTRY_BODY)
    monkeypatch.setenv("JUSTERP_FRONTEND_BUNDLES_DIR", str(store))

    admin = await asyncpg.connect(ADMIN_DSN)
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    try:
        await admin.execute(
            "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
            tenant_id,
            "Frontend Bundles",
            f"fb67-{tenant_id.hex[:12]}",
        )
        await create_identity_user(admin, user_id, f"fb67-{user_id.hex}@test.example")
        await admin.execute(
            'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
        )
        role_id = uuid.uuid4()
        await admin.execute(
            "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, 'Tenant Admin')",
            role_id,
            tenant_id,
        )
        await admin.execute(
            "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
            tenant_id,
            user_id,
            role_id,
        )
        await admin.execute(
            "INSERT INTO meta.installed_module (name, version, state)"
            " VALUES ($1, $2, 'installed')"
            " ON CONFLICT (name) DO UPDATE SET version = $2, state = 'installed'",
            MODULE,
            VERSION,
        )
        # Flag `core` alongside `t99`: per-tenant enablement falls back
        # to every installed module while no flag is set, so disabling
        # `t99` below only hides it while another module stays enabled.
        for module in (MODULE, "core"):
            await admin.execute(
                "INSERT INTO meta.tenant_module (tenant_id, module, state)"
                " VALUES ($1, $2, 'enabled')",
                tenant_id,
                module,
            )
        manifest = install_bundle_from_dir(
            source, module=MODULE, platform_version="0.1.0", root=bundle_store_dir()
        )
        await upsert_bundle_row(admin, manifest)
        yield {"tenant_id": tenant_id, "user_id": user_id}
    finally:
        invalidate_bundle_index()
        try:
            await admin.execute("DELETE FROM meta.tenant_module WHERE tenant_id = $1", tenant_id)
            await delete_bundle_row(admin, MODULE)
            await admin.execute("DELETE FROM meta.installed_module WHERE name = $1", MODULE)
            await admin.execute("DELETE FROM core.user_role WHERE tenant_id = $1", tenant_id)
            await admin.execute("DELETE FROM core.role WHERE tenant_id = $1", tenant_id)
            await admin.execute('DELETE FROM core."user" WHERE id = $1', user_id)
            await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
            await delete_identity_user(admin, user_id)
        finally:
            remove_bundle_files(bundle_store_dir(), MODULE)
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


def _member(bundle_env: dict[str, Any]) -> dict[str, UUID]:
    return {"tenant_id": bundle_env["tenant_id"], "user_id": bundle_env["user_id"]}


async def _get(app: FastAPI, path: str, **kwargs: Any) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.get(path, **kwargs)


async def test_serves_installed_bundle_file(bundle_env: dict[str, Any]) -> None:
    response = await _get(create_app(), f"/api/v1/frontend-modules/{MODULE}/{VERSION}/{ENTRY}")
    assert response.status_code == 200
    assert response.content == ENTRY_BODY
    assert response.headers["content-type"].startswith("text/javascript")
    assert response.headers["cache-control"] == "public, max-age=31536000, immutable"
    assert response.headers["etag"] == f'"{ENTRY_SRI}"'
    assert response.headers["x-content-type-options"] == "nosniff"


async def test_serving_supports_etag_revalidation(bundle_env: dict[str, Any]) -> None:
    response = await _get(
        create_app(),
        f"/api/v1/frontend-modules/{MODULE}/{VERSION}/{ENTRY}",
        headers={"if-none-match": f'"{ENTRY_SRI}"'},
    )
    assert response.status_code == 304


async def test_serving_refuses_unknown_module_version_and_path(
    bundle_env: dict[str, Any],
) -> None:
    app = create_app()
    assert (await _get(app, "/api/v1/frontend-modules/nope/0.1.0/index.js")).status_code == 404
    assert (await _get(app, f"/api/v1/frontend-modules/{MODULE}/9.9.9/{ENTRY}")).status_code == 404
    assert (
        await _get(app, f"/api/v1/frontend-modules/{MODULE}/{VERSION}/other.js")
    ).status_code == 404


async def test_serving_refuses_path_escape(bundle_env: dict[str, Any]) -> None:
    app = create_app()
    assert (
        await _get(app, f"/api/v1/frontend-modules/{MODULE}/{VERSION}/../secret")
    ).status_code in (404, 307)
    assert (
        await _get(app, f"/api/v1/frontend-modules/{MODULE}/{VERSION}/..%2Fsecret")
    ).status_code == 404


async def test_serving_refuses_uninstalled_module(bundle_env: dict[str, Any]) -> None:
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await admin.execute(
            "UPDATE meta.installed_module SET state = 'to_remove' WHERE name = $1",
            MODULE,
        )
        invalidate_bundle_index()
        response = await _get(create_app(), f"/api/v1/frontend-modules/{MODULE}/{VERSION}/{ENTRY}")
        assert response.status_code == 404
    finally:
        await admin.execute(
            "UPDATE meta.installed_module SET state = 'installed' WHERE name = $1",
            MODULE,
        )
        invalidate_bundle_index()
        await admin.close()


async def test_serving_never_costs_a_database_connection_per_request(
    bundle_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The anonymous file route reads the database once per interval, not once per request."""
    invalidate_bundle_index()
    real_connect = asyncpg.connect
    connects: list[int] = []

    async def counting_connect(*args: Any, **kwargs: Any) -> Any:
        connects.append(1)
        return await real_connect(*args, **kwargs)

    monkeypatch.setattr(asyncpg, "connect", counting_connect)
    app = create_app()
    url = f"/api/v1/frontend-modules/{MODULE}/{VERSION}/{ENTRY}"
    for _ in range(30):
        assert (await _get(app, url)).status_code == 200
    # Unknown modules, versions and files, valid-looking and distinct, cost nothing either.
    for index in range(30):
        assert (
            await _get(app, f"/api/v1/frontend-modules/nomod{index}/1.0.{index}/a.js")
        ).status_code == 404
        assert (
            await _get(app, f"/api/v1/frontend-modules/{MODULE}/{VERSION}/x{index}.js")
        ).status_code == 404
    assert len(connects) == 1


async def test_list_returns_enabled_runtime_module(bundle_env: dict[str, Any]) -> None:
    body = (
        await _get(
            _app_for(_member(bundle_env), ("Tenant Admin",)), "/api/v1/meta/frontend-modules"
        )
    ).json()
    assert [item["module"] for item in body["modules"]] == [MODULE]
    entry = body["modules"][0]
    assert entry["version"] == VERSION
    assert entry["entry"] == f"/api/v1/frontend-modules/{MODULE}/{VERSION}/{ENTRY}"
    assert entry["integrity"] == ENTRY_SRI
    assert entry["shared"] == {"react": "19.0.0"}
    assert entry["depends"] == ["core"]
    assert entry.get("signature") is None
    assert entry["pages"] == ["/t99"]
    assert body["signing"]["required"] is False


async def test_list_answers_what_the_shell_is_tested_with(
    bundle_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The shell parses and verifies this very answer in its own tests (#637).

    After a change of the answer that is meant, write the file anew and look at the diff:
    ``UPDATE_SERVER_ANSWERS=1 pytest apps/api/tests/test_frontend_modules.py``.
    """
    # A fixed key: Ed25519 signs the same bytes the same way every time.
    private = Ed25519PrivateKey.from_private_bytes(bytes(range(32)))
    private_pem = private.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode("ascii")
    public_pem = (
        private.public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode("ascii")
    )
    monkeypatch.setenv("JUSTERP_FRONTEND_SIGNING_REQUIRED", "1")
    monkeypatch.setenv("JUSTERP_FRONTEND_SIGNING_KEY_ID", "recorded")
    monkeypatch.setenv("JUSTERP_FRONTEND_SIGNING_PUBLIC_KEY", public_pem)
    signed = {
        **_manifest(),
        "routes": ["/t99", "/app/t99/board/:id"],
        "signature": {"keyId": "recorded", "value": sign_entry_bytes(ENTRY_BODY, private_pem)},
    }
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await upsert_bundle_row(admin, parse_bundle_manifest(signed))
        answer = (
            await _get(
                _app_for(_member(bundle_env), ("Tenant Admin",)),
                "/api/v1/meta/frontend-modules",
            )
        ).json()
    finally:
        await upsert_bundle_row(admin, parse_bundle_manifest(_manifest()))
        await admin.close()
    recorded = {"entry_source": ENTRY_BODY.decode("ascii"), "answer": answer}
    if os.environ.get("UPDATE_SERVER_ANSWERS"):
        ANSWER.write_text(json.dumps(recorded, indent=2) + "\n", encoding="utf-8")
    assert recorded == json.loads(ANSWER.read_text(encoding="utf-8"))


async def test_list_names_the_dependencies_that_are_not_installed(
    bundle_env: dict[str, Any],
) -> None:
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        # Modules without a frontend: installed, with a failed upgrade, removed; and the kernel.
        await admin.execute(
            "INSERT INTO meta.installed_module (name, version, state) VALUES"
            " ('t99base', '0.1.0', 'installed'), ('t99old', '0.1.0', 'to_upgrade'),"
            " ('t99gone', '0.1.0', 'to_remove')"
        )
        depends = ["core", "t99base", "t99old", "t99gone", "t99never"]
        manifest = {**_manifest(), "depends": depends}
        await upsert_bundle_row(admin, parse_bundle_manifest(manifest))
        body = (
            await _get(
                _app_for(_member(bundle_env), ("Tenant Admin",)),
                "/api/v1/meta/frontend-modules",
            )
        ).json()
        assert body["modules"][0]["missing_depends"] == ["t99gone", "t99never"]
    finally:
        await admin.execute(
            "DELETE FROM meta.installed_module WHERE name IN ('t99base', 't99old', 't99gone')"
        )
        await upsert_bundle_row(admin, parse_bundle_manifest(_manifest()))
        await admin.close()


async def test_list_supports_etag(bundle_env: dict[str, Any]) -> None:
    app = _app_for(_member(bundle_env), ("Tenant Admin",))
    first = await _get(app, "/api/v1/meta/frontend-modules")
    assert first.status_code == 200
    etag = first.headers["etag"]
    second = await _get(app, "/api/v1/meta/frontend-modules", headers={"if-none-match": etag})
    assert second.status_code == 304


async def test_list_hides_module_disabled_for_tenant(bundle_env: dict[str, Any]) -> None:
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await admin.execute(
            "UPDATE meta.tenant_module SET state = 'disabled' WHERE tenant_id = $1 AND module = $2",
            bundle_env["tenant_id"],
            MODULE,
        )
        body = (
            await _get(
                _app_for(_member(bundle_env), ("Tenant Admin",)),
                "/api/v1/meta/frontend-modules",
            )
        ).json()
        assert body["modules"] == []
    finally:
        await admin.execute(
            "UPDATE meta.tenant_module SET state = 'enabled' WHERE tenant_id = $1 AND module = $2",
            bundle_env["tenant_id"],
            MODULE,
        )
        await admin.close()


async def test_list_hides_bundle_without_install(
    bundle_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await admin.execute("DELETE FROM meta.frontend_bundle WHERE module = $1", MODULE)
        body = (
            await _get(
                _app_for(_member(bundle_env), ("Tenant Admin",)),
                "/api/v1/meta/frontend-modules",
            )
        ).json()
        assert body["modules"] == []
    finally:
        manifest = parse_bundle_manifest(_manifest())
        await upsert_bundle_row(admin, manifest)
        await admin.close()


async def test_list_reflects_signing_configuration(
    bundle_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    private = Ed25519PrivateKey.generate()
    public_pem = (
        private.public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode("utf-8")
    )
    monkeypatch.setenv("JUSTERP_FRONTEND_SIGNING_REQUIRED", "1")
    monkeypatch.setenv("JUSTERP_FRONTEND_SIGNING_KEY_ID", "2026-11")
    monkeypatch.setenv("JUSTERP_FRONTEND_SIGNING_PUBLIC_KEY", public_pem)
    body = (
        await _get(
            _app_for(_member(bundle_env), ("Tenant Admin",)), "/api/v1/meta/frontend-modules"
        )
    ).json()
    assert body["signing"]["required"] is True
    assert body["signing"]["key_id"] == "2026-11"
    assert body["signing"]["public_key"]["kty"] == "OKP"
    assert body["signing"]["public_key"]["crv"] == "Ed25519"


async def test_navigation_includes_runtime_bundle_entry(
    bundle_env: dict[str, Any],
) -> None:
    body = (
        await _get(_app_for(_member(bundle_env), ("Tenant Admin",)), "/api/v1/meta/navigation")
    ).json()
    assert any(
        item["path"] == "/t99" and item["section"] == "Extras" and item["label"] == "T99 Board"
        for item in body["navigation"]
    )


async def test_navigation_leaves_out_the_bundle_of_a_blocked_module(
    bundle_env: dict[str, Any],
) -> None:
    admin = await asyncpg.connect(ADMIN_DSN)
    profile_id = uuid.uuid4()
    tenant_id = bundle_env["tenant_id"]
    try:
        await admin.execute(
            "INSERT INTO core.module_profile (id, tenant_id, name, blocked_modules)"
            " VALUES ($1, $2, 'No bundle', ARRAY[$3])",
            profile_id,
            tenant_id,
            MODULE,
        )
        await admin.execute(
            "INSERT INTO core.user_module_profile (tenant_id, user_id, profile_id)"
            " VALUES ($1, $2, $3)",
            tenant_id,
            bundle_env["user_id"],
            profile_id,
        )
        body = (
            await _get(_app_for(_member(bundle_env), ("Tenant Admin",)), "/api/v1/meta/navigation")
        ).json()
    finally:
        await admin.execute("DELETE FROM core.user_module_profile WHERE tenant_id = $1", tenant_id)
        await admin.execute("DELETE FROM core.module_profile WHERE tenant_id = $1", tenant_id)
        await admin.close()
    assert not [item for item in body["navigation"] if item["path"] == "/t99"]
    assert MODULE not in body["enabled_modules"]
