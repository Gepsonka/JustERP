"""Platform API tests (issue #104 slice 2, #83 jobs/uninstall items).

``/api/v1/platform/...`` is the operator API: tenants, database-level
module install/upgrade/uninstall as background jobs with progress, and
per-tenant enable/disable with the same plans as the tenant API and CLI.
Every route needs the ``platform_admin`` claim — a Tenant Admin is not a
platform admin — and platform responses carry no tenant business data.

The manifests live in a throwaway ``JUSTERP_MODULES_DIR`` with neutral
scratch modules (never a business module); install/upgrade tests run the
real migration + metadata-sync engine on scratch schemas that the
fixture drops. Auth user creation is faked (a real ``identity.user`` row, a
random id) so no sidecar credentials or network are involved.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import UUID

import asyncpg
import httpx
import pytest
import pytest_asyncio
from erp_api.main import create_app
from erp_api.platform import require_platform_admin, set_auth_user_creator
from erp_core.db import CheckedConnection, close_pool
from erp_core.deps import RequestContext, configure_verifier, get_request_context
from erp_core.testing import create_identity_user, delete_identity_user, record_published
from fastapi import FastAPI

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")

pytestmark = pytest.mark.db

_MIGRATION_1 = (
    "create schema if not exists {mod};\n"
    "create table {mod}.widget (\n"
    "  id uuid primary key default gen_random_uuid(),\n"
    "  tenant_id uuid not null\n"
    ");\n"
)


def _link_dir(link: Path, target: Path) -> None:
    """Symlink ``target`` at ``link``, or copy it where symlinks need privileges (Windows)."""
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        shutil.copytree(target, link)


def _write_scratch_module(modules_dir: Any, name: str, *, depends: str = "") -> None:
    module_dir = modules_dir / name
    (module_dir / "migrations").mkdir(parents=True, exist_ok=True)
    manifest = (
        f"name: {name}\ntitle: {name}\nversion: 1.0.0\napplication: true\n"
        f"category: Technical\nsummary: scratch\n{depends}"
    )
    (module_dir / "module.yaml").write_text(manifest)
    (module_dir / "migrations" / "0001_init.sql").write_text(_MIGRATION_1.format(mod=name))


def _write_scratch_module_with_system(
    modules_dir: Any,
    name: str,
    *,
    system_library: str = "",
    python_import: str = "",
) -> None:
    """Scratch module with undeployable system needs and/or Python imports."""
    module_dir = modules_dir / name
    (module_dir / "migrations").mkdir(parents=True, exist_ok=True)
    checks = ""
    if system_library:
        checks += f"  - system_library: {system_library}\n"
    if python_import:
        checks += f"  - python_import: {python_import}\n"
    provides = "provides:\n  features: [scratch.render]\n" if checks else ""
    manifest = (
        f"name: {name}\ntitle: {name}\nversion: 1.0.0\napplication: true\n"
        f"category: Technical\nsummary: scratch\n{provides}"
        f"{'available_when:\n' if checks else ''}{checks}"
    )
    (module_dir / "module.yaml").write_text(manifest)
    (module_dir / "migrations" / "0001_init.sql").write_text(_MIGRATION_1.format(mod=name))


def _write_stub_lock(modules_dir: Path, packages: dict[str, tuple[str, str]]) -> None:
    """Minimal ``uv.lock`` next to a scratch modules dir (``{name: (version, hash)}``)."""
    lines = ["version = 1"]
    for name in sorted(packages):
        version, digest = packages[name]
        lines += [
            "",
            "[[package]]",
            f'name = "{name}"',
            f'version = "{version}"',
            'source = { registry = "https://pypi.org/simple" }',
            f'sdist = {{ url = "https://example/{name}.tar.gz", hash = "sha256:{digest}" }}',
        ]
    (modules_dir.parent / "uv.lock").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _write_scratch_pyproject(modules_dir: Any, name: str, dependencies: list[str]) -> None:
    """Give a scratch module a Python package with third-party deps."""
    module_dir = modules_dir / name
    quoted = ", ".join(f'"{dep}"' for dep in dependencies)
    (module_dir / "pyproject.toml").write_text(
        f'[project]\nname = "scratch-{name}"\nversion = "0.1.0"\ndependencies = [{quoted}]\n',
        encoding="utf-8",
    )


@pytest_asyncio.fixture
async def platform_env(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[dict[str, Any]]:
    """Throwaway manifests plus owner cleanup for every platform row this suite makes."""
    modules_dir = tmp_path_factory.mktemp("platform104") / "modules"
    modules_dir.mkdir()
    # Metadata sync validates against ``schemas/*.schema.json`` relative to
    # the repo root (the parent of the modules directory): link the real
    # schemas in, the way the module-upgrade suite does.
    repo_root = Path(__file__).resolve().parents[3]
    schemas_link = modules_dir.parent / "schemas"
    if not schemas_link.exists():
        _link_dir(schemas_link, repo_root / "schemas")
    # Scratch modules stand alone with no kernel dependency (§9.11): the
    # install job resolves the dependency closure without ever naming core.
    _write_scratch_module(modules_dir, "plat_widget", depends="")
    _write_scratch_module(modules_dir, "plat_gadget", depends="depends: [plat_widget]\n")
    monkeypatch.setenv("JUSTERP_MODULES_DIR", str(modules_dir))

    created_users: list[UUID] = []

    async def _fake_auth_user(email: str, password: str) -> str:
        del password
        admin = await asyncpg.connect(ADMIN_DSN)
        try:
            user_id = uuid.uuid4()
            await create_identity_user(admin, user_id, f"{user_id.hex}-{email}"[:255])
            created_users.append(user_id)
            return str(user_id)
        finally:
            await admin.close()

    set_auth_user_creator(_fake_auth_user)
    state: dict[str, Any] = {"modules_dir": modules_dir, "tenants": [], "users": created_users}
    try:
        yield state
    finally:
        set_auth_user_creator(None)
        admin = await asyncpg.connect(ADMIN_DSN)
        try:
            for slug in state["tenants"]:
                tenant_id = await admin.fetchval("SELECT id FROM core.tenant WHERE slug = $1", slug)
                if tenant_id is None:
                    continue
                tid = UUID(str(tenant_id))
                await admin.execute("DELETE FROM meta.tenant_module WHERE tenant_id = $1", tid)
                await admin.execute("DELETE FROM core.user_role WHERE tenant_id = $1", tid)
                await admin.execute("DELETE FROM core.role WHERE tenant_id = $1", tid)
                user_rows = await admin.fetch(
                    'SELECT id FROM core."user" WHERE active_tenant_id = $1', tid
                )
                for row in user_rows:
                    await admin.execute('DELETE FROM core."user" WHERE id = $1', row["id"])
                await admin.execute("DELETE FROM core.tenant WHERE id = $1", tid)
            await admin.execute(
                "DELETE FROM core.platform_job WHERE module IN "
                "('plat_widget', 'plat_gadget', 'plat_sysdep', 'plat_pydep', 'plat_broken')"
            )
            for name in ("plat_gadget", "plat_widget", "plat_sysdep", "plat_pydep", "plat_broken"):
                await admin.execute("DELETE FROM meta.patch WHERE module = $1", name)
                await admin.execute("DELETE FROM meta.field WHERE module = $1", name)
                await admin.execute("DELETE FROM meta.entity WHERE module = $1", name)
                await admin.execute("DELETE FROM meta.module_migrations WHERE module = $1", name)
                await admin.execute("DELETE FROM meta.installed_module WHERE name = $1", name)
                await admin.execute(f"DROP SCHEMA IF EXISTS {name} CASCADE")
            for user_id in created_users:
                with_batch = await admin.fetchval(
                    'SELECT 1 FROM core."user" WHERE id = $1', user_id
                )
                if with_batch is not None:
                    await admin.execute('DELETE FROM core."user" WHERE id = $1', user_id)
                await delete_identity_user(admin, user_id)
        finally:
            await admin.close()


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
    yield
    await close_pool()


def _platform_app() -> FastAPI:
    """App whose platform dependency trusts a platform operator (no JWT)."""
    app = create_app()

    async def _operator() -> RequestContext:
        return RequestContext(
            user_id=str(uuid.uuid4()),
            tenant_id="",
            roles=(),
            platform_admin=True,
            principal_type="user",
            scopes=(),
        )

    app.dependency_overrides[require_platform_admin] = _operator
    return app


class _StubVerifier:
    """Fake JWKS verifier: returns canned claims so the real guard runs."""

    def __init__(self, claims: dict[str, Any]) -> None:
        self._claims = claims

    async def verify_token(self, token: str) -> dict[str, Any]:
        del token
        return dict(self._claims)


@pytest_asyncio.fixture
async def _verifier_teardown() -> AsyncIterator[None]:
    try:
        yield
    finally:
        configure_verifier(None)


async def _request(app: FastAPI, method: str, path: str, **kwargs: Any) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.request(method, path, **kwargs)


async def _wait_job(app: FastAPI, job_id: str, *, timeout: float = 60.0) -> dict[str, Any]:
    """Poll a platform job until it leaves queued/running (tests the poll loop)."""
    deadline = asyncio.get_event_loop().time() + timeout
    last: dict[str, Any] = {}
    while True:
        response = await _request(app, "GET", f"/api/v1/platform/jobs/{job_id}")
        assert response.status_code == 200, response.text
        last = response.json()
        if last["state"] not in ("queued", "running"):
            return last
        assert asyncio.get_event_loop().time() < deadline, f"job {job_id} never finished: {last}"
        await asyncio.sleep(0.2)


async def _create_tenant(app: FastAPI, state: dict[str, Any], slug: str) -> dict[str, Any]:
    raw: Any = (
        await _request(
            app,
            "POST",
            "/api/v1/platform/tenants",
            json={"slug": slug, "admin_email": f"{slug}@example.com", "modules": []},
        )
    ).json()
    assert isinstance(raw, dict)
    body: dict[str, Any] = dict(raw)
    state["tenants"].append(slug)
    return body


# ---------------------------------------------------------------------------
# Auth: tenant admins get 403 on every platform route
# ---------------------------------------------------------------------------


async def test_tenant_admin_gets_403_on_every_platform_route(
    platform_env: dict[str, Any], _verifier_teardown: None
) -> None:
    _ = platform_env
    # The real guard runs: a verified tenant-admin token (no platform_admin
    # claim) is refused on every platform route, including job reads.
    configure_verifier(
        _StubVerifier(  # type: ignore[arg-type]
            {
                "sub": str(uuid.uuid4()),
                "tenant_id": str(uuid.uuid4()),
                "roles": ["Tenant Admin"],
                "platform_admin": False,
            }
        )
    )
    app = create_app()
    headers = {"Authorization": "Bearer stub-token"}
    routes: list[tuple[str, str, dict[str, Any]]] = [
        ("GET", "/api/v1/platform/health", {}),
        ("GET", "/api/v1/platform/tenants", {}),
        ("POST", "/api/v1/platform/tenants", {"json": {"slug": "x", "admin_email": "a@b.c"}}),
        ("GET", "/api/v1/platform/tenants/acme", {}),
        ("POST", "/api/v1/platform/tenants/acme/modules/core/enable", {"json": {}}),
        ("POST", "/api/v1/platform/tenants/acme/modules/core/disable", {"json": {}}),
        ("GET", "/api/v1/platform/modules", {}),
        ("POST", "/api/v1/platform/modules/core/install", {"json": {}}),
        ("POST", "/api/v1/platform/modules/core/upgrade", {"json": {}}),
        ("POST", "/api/v1/platform/modules/core/uninstall", {"json": {}}),
        ("GET", f"/api/v1/platform/jobs/{uuid.uuid4()}", {}),
    ]
    for method, path, kwargs in routes:
        response = await _request(app, method, path, headers=headers, **kwargs)
        assert response.status_code == 403, f"{method} {path}: {response.status_code}"
        assert response.json()["type"] == "forbidden"


async def test_platform_token_without_tenant_claim_still_works(
    platform_env: dict[str, Any], _verifier_teardown: None
) -> None:
    """Operators in a fresh deployment belong to no tenant: no tenant_id claim."""
    _ = platform_env
    configure_verifier(
        _StubVerifier(  # type: ignore[arg-type]
            {"sub": str(uuid.uuid4()), "platform_admin": True}
        )
    )
    app = create_app()
    response = await _request(
        app, "GET", "/api/v1/platform/health", headers={"Authorization": "Bearer op"}
    )
    assert response.status_code == 200, response.text


async def test_missing_token_is_401_on_platform_routes() -> None:
    app = create_app()
    response = await _request(app, "GET", "/api/v1/platform/health")
    assert response.status_code == 401


# ---------------------------------------------------------------------------
# Health, tenants
# ---------------------------------------------------------------------------


async def test_platform_health_reports_counts_not_data(platform_env: dict[str, Any]) -> None:
    _ = platform_env
    body = (await _request(_platform_app(), "GET", "/api/v1/platform/health")).json()
    assert body["status"] == "ok"
    assert body["database"] == "ok"
    assert isinstance(body["installed_modules"], int)
    assert isinstance(body["tenants"], int)
    assert "email" not in str(body).lower()


async def test_platform_create_and_get_tenant(platform_env: dict[str, Any]) -> None:
    app = _platform_app()
    slug = f"plt-{uuid.uuid4().hex[:10]}"
    created = await _create_tenant(app, platform_env, slug)
    assert created["slug"] == slug
    assert created["enabled_modules"] == []
    assert created["admin_email"] == f"{slug}@example.com"
    assert len(created["admin_password_once"]) >= 16
    # The one-time password is returned once, never stored alongside the tenant.
    detail = (await _request(app, "GET", f"/api/v1/platform/tenants/{slug}")).json()
    assert detail["slug"] == slug
    assert detail["enabled_modules"] == []
    assert "admin_password_once" not in detail
    assert "email" not in str(detail)
    listed = (await _request(app, "GET", "/api/v1/platform/tenants")).json()
    assert any(row["slug"] == slug for row in listed)
    assert all("email" not in str(row) for row in listed)
    # Re-running with the same slug conflicts instead of duplicating.
    conflict = await _request(
        app,
        "POST",
        "/api/v1/platform/tenants",
        json={"slug": slug, "admin_email": "other@example.com"},
    )
    assert conflict.status_code == 409


@pytest.mark.parametrize(
    ("commit", "status", "account_deleted"),
    [("lost after", 201, False), ("lost before", 500, True), ("unknown", 500, False)],
)
async def test_platform_create_tenant_with_a_broken_commit(
    platform_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    commit: str,
    status: int,
    *,
    account_deleted: bool,
) -> None:
    """The admin's sign-in account goes only when the tenant is certainly not there (#409)."""
    slug = f"broken-{uuid.uuid4().hex[:8]}"
    platform_env["tenants"].append(slug)
    deleted: list[str] = []
    execute = CheckedConnection.execute

    async def _broken(self: CheckedConnection, query: str, *args: Any, **options: Any) -> str:
        if query != "COMMIT;":
            return await execute(self, query, *args, **options)
        if commit == "lost before":
            self.terminate()
        else:
            await execute(self, query)
        raise asyncpg.ConnectionDoesNotExistError("connection was closed")

    async def _unknown(*_: object) -> None:
        return None

    async def _delete(user_id: str) -> None:
        deleted.append(user_id)

    monkeypatch.setattr(CheckedConnection, "execute", _broken)
    monkeypatch.setattr("erp_api.platform._delete_auth_user", _delete)
    if commit == "unknown":
        monkeypatch.setattr("erp_core.db._was_committed", _unknown)
    transport = httpx.ASGITransport(app=_platform_app(), raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/api/v1/platform/tenants",
            json={"slug": slug, "admin_email": f"{slug}@example.com", "modules": []},
        )
    assert response.status_code == status, response.text
    assert ("admin_password_once" in response.json()) is (status == 201)
    assert bool(deleted) is account_deleted


async def test_platform_create_tenant_validates_input(platform_env: dict[str, Any]) -> None:
    _ = platform_env
    app = _platform_app()
    bad_slug = await _request(
        app, "POST", "/api/v1/platform/tenants", json={"slug": "BAD!", "admin_email": "a@b.c"}
    )
    assert bad_slug.status_code in (400, 422)
    bad_email = await _request(
        app,
        "POST",
        "/api/v1/platform/tenants",
        json={"slug": f"plt-{uuid.uuid4().hex[:10]}", "admin_email": "not-an-email"},
    )
    assert bad_email.status_code == 400
    unknown_module = await _request(
        app,
        "POST",
        "/api/v1/platform/tenants",
        json={
            "slug": f"plt-{uuid.uuid4().hex[:10]}",
            "admin_email": "a@b.c",
            "modules": ["no_such_mod"],
        },
    )
    assert unknown_module.status_code == 400


async def test_platform_tenant_module_enable_disable(platform_env: dict[str, Any]) -> None:
    app = _platform_app()
    slug = f"plt-{uuid.uuid4().hex[:10]}"
    await _create_tenant(app, platform_env, slug)
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        tenant_id = await admin.fetchval("SELECT id FROM core.tenant WHERE slug = $1", slug)
    finally:
        await admin.close()
    # Install the scratch module first: enabling needs it installed.
    async with record_published(ADMIN_DSN, "meta_changed") as published:
        install = await _request(
            app, "POST", "/api/v1/platform/modules/plat_widget/install", json={}
        )
        assert install.status_code == 202, install.text
        final = await _wait_job(app, install.json()["id"])
        assert final["state"] == "succeeded", final
        # Installing changed the catalogue: every process evicts (issue #361).
        # The module's catalogue rows and its installed_module row merge into
        # the module scope or, with the entity rows, evict-everything.
        evict_all = {"tenant_id": None, "entity_key": None, "module": None}
        await published.wait_for(
            lambda message: (
                message.json() == evict_all
                or message.json() == {**evict_all, "module": "plat_widget"}
            )
        )

    preview = (
        await _request(
            app,
            "POST",
            f"/api/v1/platform/tenants/{slug}/modules/plat_widget/enable",
            json={"preview": True},
        )
    ).json()
    assert preview["applied"] is False
    assert "plat_widget" in preview["to_enable"]
    async with record_published(ADMIN_DSN, "meta_changed") as published:
        applied = (
            await _request(
                app, "POST", f"/api/v1/platform/tenants/{slug}/modules/plat_widget/enable", json={}
            )
        ).json()
        await published.wait_for(
            lambda message: (
                message.json() == {"tenant_id": str(tenant_id), "entity_key": None, "module": None}
            )
        )
    assert applied["applied"] is True

    conflict = await _request(
        app, "POST", f"/api/v1/platform/tenants/{slug}/modules/core/disable", json={}
    )
    # The kernel is never a tenant module: the API refuses it.
    assert conflict.status_code == 400

    disable_preview = (
        await _request(
            app,
            "POST",
            f"/api/v1/platform/tenants/{slug}/modules/plat_widget/disable",
            json={"preview": True},
        )
    ).json()
    assert disable_preview["applied"] is False
    assert disable_preview["to_disable"] == ["plat_widget"]
    disabled = (
        await _request(
            app, "POST", f"/api/v1/platform/tenants/{slug}/modules/plat_widget/disable", json={}
        )
    ).json()
    assert disabled["applied"] is True


# ---------------------------------------------------------------------------
# Module catalog, install/upgrade jobs, uninstall
# ---------------------------------------------------------------------------


async def test_platform_modules_catalog(platform_env: dict[str, Any]) -> None:
    _ = platform_env
    body = (await _request(_platform_app(), "GET", "/api/v1/platform/modules")).json()
    by_name = {row["name"]: row for row in body}
    assert {"plat_widget", "plat_gadget"} <= set(by_name)
    assert "core" not in by_name
    widget = by_name["plat_widget"]
    assert widget["available_version"] == "1.0.0"
    assert widget["tenants_using"] == 0
    assert "email" not in str(body)


async def test_platform_install_preview_refuses_missing_system_library(
    platform_env: dict[str, Any],
) -> None:
    """System libraries refuse the preview; Python imports do not (installed later)."""
    modules_dir = Path(platform_env["modules_dir"])
    _write_scratch_module_with_system(
        modules_dir, "plat_sysdep", system_library="definitely-not-a-real-lib-xyz"
    )
    app = _platform_app()
    preview = await _request(
        app, "POST", "/api/v1/platform/modules/plat_sysdep/install?preview=true", json={}
    )
    assert preview.status_code == 400, preview.text
    assert "rebuild the backend image" in preview.text
    assert "definitely-not-a-real-lib-xyz" in preview.text
    # A missing Python import is installable, so the preview still plans.
    _write_scratch_module_with_system(
        modules_dir, "plat_pydep", python_import="definitely_not_a_real_module_xyz"
    )
    planned = await _request(
        app, "POST", "/api/v1/platform/modules/plat_pydep/install?preview=true", json={}
    )
    assert planned.status_code == 200, planned.text
    assert planned.json()["to_install"] == ["plat_pydep"]


async def test_platform_install_job_refuses_missing_system_library(
    platform_env: dict[str, Any],
) -> None:
    """The job re-validates system libraries and fails naming them."""
    modules_dir = Path(platform_env["modules_dir"])
    _write_scratch_module_with_system(
        modules_dir, "plat_sysdep", system_library="definitely-not-a-real-lib-xyz"
    )
    app = _platform_app()
    posted = await _request(app, "POST", "/api/v1/platform/modules/plat_sysdep/install", json={})
    assert posted.status_code == 202, posted.text
    final = await _wait_job(app, posted.json()["id"])
    assert final["state"] == "failed", final
    assert "rebuild the backend image" in final["error"]
    assert "definitely-not-a-real-lib-xyz" in final["error"]


async def test_a_failed_platform_job_records_no_row_values(
    platform_env: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    modules_dir = Path(platform_env["modules_dir"])
    _write_scratch_module(modules_dir, "plat_leaks")
    migration = modules_dir / "plat_leaks" / "migrations" / "0001_init.sql"
    migration.write_text(
        "insert into events.schedule_state (tenant_id, schedule)"
        " values (gen_random_uuid(), 'Jane Roe' || repeat('x', 300));\n"
    )
    app = _platform_app()
    posted = await _request(app, "POST", "/api/v1/platform/modules/plat_leaks/install", json={})
    assert posted.status_code == 202, posted.text
    final = await _wait_job(app, posted.json()["id"])

    assert final["state"] == "failed", final
    assert "ck_schedule_state_schedule_length" in final["error"]
    for text in (final["error"], final["log"], caplog.text):
        assert "Jane" not in text


async def test_platform_upgrade_preview_refuses_missing_system_library(
    platform_env: dict[str, Any],
) -> None:
    """Upgrade validates system libraries exactly like install does."""
    modules_dir = Path(platform_env["modules_dir"])
    _write_scratch_module_with_system(
        modules_dir, "plat_sysdep", system_library="definitely-not-a-real-lib-xyz"
    )
    app = _platform_app()
    preview = await _request(
        app, "POST", "/api/v1/platform/modules/plat_sysdep/upgrade?preview=true", json={}
    )
    assert preview.status_code == 400, preview.text
    assert "rebuild the backend image" in preview.text


async def test_platform_install_job_installs_python_requirements(
    platform_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A job installs missing Python requirements through the stubbed installer."""
    import erp_core.modules.runtime as runtime_module

    modules_dir = Path(platform_env["modules_dir"])
    _write_scratch_module_with_system(modules_dir, "plat_pydep", python_import="sys")
    _write_scratch_pyproject(modules_dir, "plat_pydep", ["definitely-not-installed-xyz>=1"])
    _write_stub_lock(modules_dir, {"definitely-not-installed-xyz": ("9.9", "a" * 64)})
    calls: list[tuple[str, list[str]]] = []

    def fake_install(module: str, requirements: list[object], **kwargs: object) -> list[str]:
        calls.append((module, [str(requirement) for requirement in requirements]))
        assert kwargs.get("lock") is not None
        return ["definitely-not-installed-xyz"]

    monkeypatch.setattr(runtime_module, "install_python_requirements", fake_install)
    app = _platform_app()
    posted = await _request(app, "POST", "/api/v1/platform/modules/plat_pydep/install", json={})
    assert posted.status_code == 202, posted.text
    final = await _wait_job(app, posted.json()["id"])
    assert final["state"] == "succeeded", final
    assert calls
    assert calls[0][0] == "plat_pydep"
    assert any("definitely-not-installed-xyz" in name for name in calls[0][1])


async def test_platform_install_refuses_without_platform_lock(
    platform_env: dict[str, Any],
) -> None:
    """A module needing Python requirements without a platform lock is refused.

    Out-of-tree deployments can point ``JUSTERP_MODULES_DIR`` at a directory
    with no ``uv.lock`` next to it: the job cannot resolve the closure, so it
    fails precisely instead of installing unpinned or silently skipping.
    """
    modules_dir = Path(platform_env["modules_dir"])
    _write_scratch_module_with_system(modules_dir, "plat_nolock", python_import="sys")
    _write_scratch_pyproject(modules_dir, "plat_nolock", ["definitely-not-installed-xyz>=1"])
    lock_file = modules_dir.parent / "uv.lock"
    saved_lock = lock_file.read_text(encoding="utf-8") if lock_file.is_file() else None
    lock_file.unlink(missing_ok=True)
    try:
        app = _platform_app()
        posted = await _request(
            app, "POST", "/api/v1/platform/modules/plat_nolock/install", json={}
        )
        assert posted.status_code == 202, posted.text
        final = await _wait_job(app, posted.json()["id"])
        assert final["state"] == "failed", final
        assert "no platform lock" in final["error"]
        assert "uv.lock" in final["error"]
    finally:
        if saved_lock is not None:
            lock_file.write_text(saved_lock, encoding="utf-8")


async def test_platform_install_job_fails_when_import_still_missing(
    platform_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Post-install import verification fails precisely when the import still fails."""
    import erp_core.modules.runtime as runtime_module

    modules_dir = Path(platform_env["modules_dir"])
    _write_scratch_module_with_system(
        modules_dir, "plat_broken", python_import="definitely_not_a_real_module_xyz"
    )
    _write_scratch_pyproject(modules_dir, "plat_broken", ["definitely-not-installed-xyz>=1"])
    _write_stub_lock(modules_dir, {"definitely-not-installed-xyz": ("9.9", "a" * 64)})
    monkeypatch.setattr(
        runtime_module,
        "install_python_requirements",
        lambda module, requirements, **kwargs: ["definitely-not-installed-xyz"],
    )
    app = _platform_app()
    posted = await _request(app, "POST", "/api/v1/platform/modules/plat_broken/install", json={})
    assert posted.status_code == 202, posted.text
    final = await _wait_job(app, posted.json()["id"])
    assert final["state"] == "failed", final
    assert "still fails" in final["error"]
    assert "definitely_not_a_real_module_xyz" in final["error"]


async def test_platform_uninstall_cleans_module_store(
    platform_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Uninstall drops the module's runtime store directory."""
    from erp_core.modules import runtime as runtime_module

    store = tmp_path / "uninstall-store"
    monkeypatch.setenv("JUSTERP_MODULE_STORE", str(store))
    lib = runtime_module.module_lib_dir("plat_widget")
    lib.mkdir(parents=True)
    (lib / "stale.py").write_text("x = 1\n", encoding="utf-8")
    app = _platform_app()
    install = await _request(app, "POST", "/api/v1/platform/modules/plat_widget/install", json={})
    assert install.status_code == 202, install.text
    assert (await _wait_job(app, install.json()["id"]))["state"] == "succeeded"
    preview = await _request(
        app, "POST", "/api/v1/platform/modules/plat_widget/uninstall?preview=true", json={}
    )
    assert preview.status_code == 200, preview.text
    uninstall = await _request(
        app,
        "POST",
        "/api/v1/platform/modules/plat_widget/uninstall",
        json={"confirm": "plat_widget"},
    )
    assert uninstall.status_code == 202, uninstall.text
    final = await _wait_job(app, uninstall.json()["id"])
    assert final["state"] == "succeeded", final
    assert not (store / "plat_widget").exists()


async def test_platform_install_preview_then_job(platform_env: dict[str, Any]) -> None:
    _ = platform_env
    app = _platform_app()
    preview = await _request(
        app, "POST", "/api/v1/platform/modules/plat_widget/install?preview=true", json={}
    )
    assert preview.status_code == 200, preview.text
    plan = preview.json()
    assert plan["to_install"] == ["plat_widget"]
    assert plan["applied"] is False

    posted = await _request(app, "POST", "/api/v1/platform/modules/plat_widget/install", json={})
    assert posted.status_code == 202, posted.text
    job = posted.json()
    assert job["state"] == "queued"
    UUID(job["id"])  # unguessable UUID, not a sequence
    final = await _wait_job(app, job["id"])
    assert final["state"] == "succeeded", final
    assert final["progress"]["step"] == "done"
    assert "done" in final["log"]
    assert final["error"] is None
    assert final["requested_by"] is not None  # audited: who ran it

    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        state = await admin.fetchval(
            "SELECT state FROM meta.installed_module WHERE name = 'plat_widget'"
        )
        assert state == "installed"
    finally:
        await admin.close()

    # Idempotent re-run: no pending migrations, still a success.
    rerun = await _request(app, "POST", "/api/v1/platform/modules/plat_widget/install", json={})
    assert rerun.status_code == 202
    assert (await _wait_job(app, rerun.json()["id"]))["state"] == "succeeded"


async def test_platform_concurrent_operation_is_refused(platform_env: dict[str, Any]) -> None:
    _ = platform_env
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await admin.execute(
            "INSERT INTO core.platform_job (operation, module, state)"
            " VALUES ('install', 'plat_widget', 'queued')"
        )
        try:
            response = await _request(
                _platform_app(), "POST", "/api/v1/platform/modules/plat_gadget/install", json={}
            )
            assert response.status_code == 409, response.text
            assert "already running" in response.json()["detail"]
        finally:
            await admin.execute("DELETE FROM core.platform_job WHERE state = 'queued'")
    finally:
        await admin.close()


async def test_platform_install_checks_patches_before_the_first_migration(
    platform_env: dict[str, Any],
) -> None:
    """A patch that breaks the rules leaves the modules before it uninstalled too."""
    modules_dir = Path(platform_env["modules_dir"])
    entity = modules_dir / "plat_widget" / "metadata" / "entities" / "widget.yaml"
    entity.parent.mkdir(parents=True)
    entity.write_text(
        "entity: Widget\nmodule: plat_widget\ntable: plat_widget.widget\n"
        "label: Widget\nfields: []\n"
    )
    _write_scratch_module(modules_dir, "plat_broken", depends="depends: [plat_widget]\n")

    def write_patch(module: str, field: str) -> None:
        path = modules_dir / module / "metadata" / "patches" / "widget.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"target: plat_widget.Widget\nadd_fields:\n  - {field}\n")

    app = _platform_app()

    async def install(module: str) -> dict[str, Any]:
        posted = await _request(app, "POST", f"/api/v1/platform/modules/{module}/install", json={})
        assert posted.status_code == 202, posted.text
        return await _wait_job(app, posted.json()["id"])

    async def migrated() -> set[str]:
        admin = await asyncpg.connect(ADMIN_DSN)
        try:
            rows = await admin.fetch(
                "SELECT module FROM meta.module_migrations WHERE module LIKE 'plat\\_%'"
            )
        finally:
            await admin.close()
        return {str(row["module"]) for row in rows}

    write_patch("plat_gadget", "{ name: points, type: int, required: true }")
    refused = await install("plat_gadget")
    assert refused["state"] == "failed", refused
    assert "must be nullable or have a default" in refused["error"]
    assert await migrated() == set()

    write_patch("plat_gadget", "{ name: points, type: int }")
    assert (await install("plat_gadget"))["state"] == "succeeded"
    # The column is there now, whichever of the two is installed first.
    write_patch("plat_broken", "{ name: points, type: int }")
    refused = await install("plat_broken")
    assert refused["state"] == "failed", refused
    assert (
        "modules 'plat_gadget' and 'plat_broken' both add the column plat_widget.widget.points"
        in refused["error"]
    )
    assert await migrated() == {"plat_widget", "plat_gadget"}


async def test_platform_invalid_module_name_is_rejected(platform_env: dict[str, Any]) -> None:
    _ = platform_env
    app = _platform_app()
    for bad in ("../core", "foo-bar!", "DROP TABLE x", ""):
        response = await _request(app, "POST", f"/api/v1/platform/modules/{bad}/install", json={})
        assert response.status_code in (400, 404, 405, 422), (bad, response.status_code)
    unknown = await _request(app, "POST", "/api/v1/platform/modules/no_such_mod/install", json={})
    assert unknown.status_code == 404


async def test_platform_uninstall_preview_confirm_and_keeps_data(
    platform_env: dict[str, Any],
) -> None:
    app = _platform_app()
    slug = f"plt-{uuid.uuid4().hex[:10]}"
    await _create_tenant(app, platform_env, slug)
    install = await _request(app, "POST", "/api/v1/platform/modules/plat_widget/install", json={})
    assert install.status_code == 202
    assert (await _wait_job(app, install.json()["id"]))["state"] == "succeeded"
    await _request(
        app, "POST", f"/api/v1/platform/tenants/{slug}/modules/plat_widget/enable", json={}
    )

    preview = await _request(
        app, "POST", "/api/v1/platform/modules/plat_widget/uninstall?preview=true", json={}
    )
    assert preview.status_code == 200, preview.text
    plan = preview.json()
    assert slug in plan["enabled_tenants"]
    assert plan["requires_confirm"] == "plat_widget"

    missing_confirm = await _request(
        app, "POST", "/api/v1/platform/modules/plat_widget/uninstall", json={}
    )
    assert missing_confirm.status_code == 409
    wrong_confirm = await _request(
        app, "POST", "/api/v1/platform/modules/plat_widget/uninstall", json={"confirm": "core"}
    )
    assert wrong_confirm.status_code == 409
    purge = await _request(
        app,
        "POST",
        "/api/v1/platform/modules/plat_widget/uninstall",
        json={"confirm": "plat_widget", "purge": True},
    )
    assert purge.status_code == 400  # purge is a separate explicit step, not this slice

    uninstall = await _request(
        app,
        "POST",
        "/api/v1/platform/modules/plat_widget/uninstall",
        json={"confirm": "plat_widget"},
    )
    assert uninstall.status_code == 202, uninstall.text
    final = await _wait_job(app, uninstall.json()["id"])
    assert final["state"] == "succeeded", final

    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        state = await admin.fetchval(
            "SELECT state FROM meta.installed_module WHERE name = 'plat_widget'"
        )
        assert state == "to_remove"
        tenant_state = await admin.fetchval(
            "SELECT state FROM meta.tenant_module WHERE module = 'plat_widget'"
            " AND tenant_id = (SELECT id FROM core.tenant WHERE slug = $1)",
            slug,
        )
        assert tenant_state == "disabled"
        table = await admin.fetchval("SELECT to_regclass('plat_widget.widget')")
        assert table is not None  # data kept: the table still exists
    finally:
        await admin.close()


async def test_platform_uninstall_blocked_by_dependents(platform_env: dict[str, Any]) -> None:
    app = _platform_app()
    install = await _request(app, "POST", "/api/v1/platform/modules/plat_gadget/install", json={})
    assert install.status_code == 202
    assert (await _wait_job(app, install.json()["id"]))["state"] == "succeeded"

    preview = (
        await _request(
            app, "POST", "/api/v1/platform/modules/plat_widget/uninstall?preview=true", json={}
        )
    ).json()
    assert "plat_gadget" in preview["dependents"]
    blocked = await _request(
        app,
        "POST",
        "/api/v1/platform/modules/plat_widget/uninstall",
        json={"confirm": "plat_widget"},
    )
    assert blocked.status_code == 409
    assert "plat_gadget" in str(blocked.json()["details"])


async def test_platform_upgrade_applies_new_migration(platform_env: dict[str, Any]) -> None:
    app = _platform_app()
    install = await _request(app, "POST", "/api/v1/platform/modules/plat_widget/install", json={})
    assert install.status_code == 202
    assert (await _wait_job(app, install.json()["id"]))["state"] == "succeeded"

    modules_dir = platform_env["modules_dir"]
    (modules_dir / "plat_widget" / "migrations" / "0002_extra.sql").write_text(
        "alter table plat_widget.widget add column if not exists note text;\n"
    )
    try:
        preview = (
            await _request(
                app, "POST", "/api/v1/platform/modules/plat_widget/upgrade?preview=true", json={}
            )
        ).json()
        assert preview["pending_migrations"]["plat_widget"] == 1
        upgrade = await _request(
            app, "POST", "/api/v1/platform/modules/plat_widget/upgrade", json={}
        )
        assert upgrade.status_code == 202
        assert (await _wait_job(app, upgrade.json()["id"]))["state"] == "succeeded"
        admin = await asyncpg.connect(ADMIN_DSN)
        try:
            column = await admin.fetchval(
                "SELECT column_name FROM information_schema.columns"
                " WHERE table_schema = 'plat_widget' AND table_name = 'widget'"
                " AND column_name = 'note'"
            )
            assert column == "note"
        finally:
            await admin.close()
    finally:
        (modules_dir / "plat_widget" / "migrations" / "0002_extra.sql").unlink(missing_ok=True)
        admin = await asyncpg.connect(ADMIN_DSN)
        try:
            await admin.execute("ALTER TABLE plat_widget.widget DROP COLUMN IF EXISTS note")
            await admin.execute(
                "DELETE FROM meta.module_migrations"
                " WHERE module = 'plat_widget' AND filename = '0002_extra.sql'"
            )
        finally:
            await admin.close()


# ---------------------------------------------------------------------------
# Jobs and tenant-data isolation
# ---------------------------------------------------------------------------


async def test_platform_jobs_are_private_to_operators(platform_env: dict[str, Any]) -> None:
    _ = platform_env
    app = _platform_app()
    install = await _request(app, "POST", "/api/v1/platform/modules/plat_widget/install", json={})
    assert install.status_code == 202
    job_id = install.json()["id"]
    assert (await _wait_job(app, job_id))["state"] == "succeeded"

    missing = await _request(app, "GET", f"/api/v1/platform/jobs/{uuid.uuid4()}")
    assert missing.status_code == 404
    malformed = await _request(app, "GET", "/api/v1/platform/jobs/not-a-uuid")
    assert malformed.status_code == 404

    # The same job id through the real guard with a tenant-admin token: 403.
    real_app = create_app()
    transport = httpx.ASGITransport(app=real_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        forbidden = await client.get(f"/api/v1/platform/jobs/{job_id}")
        assert forbidden.status_code == 401  # no token at all: 401, never the job


async def test_platform_token_cannot_read_tenant_data(platform_env: dict[str, Any]) -> None:
    _ = platform_env
    app = create_app()

    async def _platform_without_membership() -> RequestContext:
        return RequestContext(
            user_id=str(uuid.uuid4()),
            tenant_id=str(uuid.uuid4()),
            roles=(),
            platform_admin=True,
            principal_type="user",
            scopes=(),
        )

    app.dependency_overrides[get_request_context] = _platform_without_membership
    response = await _request(app, "GET", "/api/v1/modules")
    # No membership in the tenant: rejected before any data, never a listing.
    assert response.status_code in (401, 403), response.text


async def test_platform_responses_carry_no_secrets(
    platform_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AUTH_INTERNAL_SECRET", "sentinel-service-key-104")
    app = _platform_app()
    slug = f"plt-{uuid.uuid4().hex[:10]}"
    created = await _create_tenant(app, platform_env, slug)
    bodies = [
        str((await _request(app, "GET", "/api/v1/platform/health")).json()),
        str((await _request(app, "GET", "/api/v1/platform/tenants")).json()),
        str((await _request(app, "GET", f"/api/v1/platform/tenants/{slug}")).json()),
        str((await _request(app, "GET", "/api/v1/platform/modules")).json()),
        str(created),
    ]
    for body in bodies:
        assert "sentinel-service-key-104" not in body
