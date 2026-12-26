"""Activation service: on_install on enable, on_upgrade on upgrade (§9.7).

Real-database tests (``db`` marker) with scratch modules under names no real
module has (the suite deletes their ``meta.installed_module`` rows): hooks
run once on first enable, not on re-enable (unless ``reinstall_on_enable``);
a failing hook rolls back the whole enable; upgrades run per tenant with
one failure not stopping the others; hooks only ever see their own tenant;
dependency order holds; the CLI, Apps API and config-as-code paths all go
through the service; no production code outside the service inserts into
``meta.tenant_module``.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from erp_core.data import TenantConnection
from erp_core.modules.activation import plan_disable, plan_enable
from erp_core.modules.errors import ModuleActivationError
from erp_core.modules.lifecycle import (
    apply_disable_plan,
    apply_enable_plan,
    fetch_enabled_tenant_ids,
    run_upgrade_for_tenants,
)
from erp_core.modules.manifest import ModuleManifest
from erp_core.modules.registration import Module, TenantContext
from erp_core.testing import record_published
from erp_core.testing.notifications import PublishedMessage

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")


def _tenant_scope(tenant_id: UUID) -> Callable[[PublishedMessage], bool]:
    """A ``meta_changed`` that evicts ``tenant_id``'s compiled metadata (issue #361)."""

    def matches(message: PublishedMessage) -> bool:
        scope = message.json()
        return scope["tenant_id"] in (str(tenant_id), None) and scope["entity_key"] is None

    return matches


pytestmark = pytest.mark.db


def _manifest(
    name: str,
    depends: tuple[str, ...] = (),
    auto_install: bool | tuple[str, ...] = False,
) -> ModuleManifest:
    return ModuleManifest(name=name, version="1.0.0", depends=depends, auto_install=auto_install)


@pytest.fixture
def scratch_manifests() -> dict[str, ModuleManifest]:
    return {
        "lc236_sales": _manifest("lc236_sales"),
        "lc236_inventory": _manifest("lc236_inventory"),
        "lc236_bridge": _manifest(
            "lc236_bridge",
            depends=("lc236_sales", "lc236_inventory"),
            auto_install=True,
        ),
    }


class RecordingModule(Module):
    """Scratch module whose hooks record calls and check tenant scoping."""

    name = "lc236_sales"

    def __init__(
        self,
        name: str,
        calls: list[tuple[str, str, UUID]],
        *,
        fail_install: bool = False,
        fail_upgrade_for: set[UUID] | None = None,
        reinstall: bool = False,
        use_marker: bool = False,
    ) -> None:
        self._calls = calls
        self._fail_install = fail_install
        self._fail_upgrade_for = fail_upgrade_for or set()
        self._reinstall_flag = reinstall
        self._use_marker = use_marker
        # ``name`` is a ClassVar on the base; per-instance override works
        # for the service (which reads ``module.name``).
        self.__dict__["name"] = name
        self.__dict__["reinstall_on_enable"] = reinstall

    async def on_install(self, tenant_ctx: TenantContext) -> None:
        connection = tenant_ctx.connection
        assert isinstance(connection, TenantConnection), "hook connection is not tenant-scoped"
        assert connection.tenant_id == tenant_ctx.tenant_id, "hook connection is not tenant-scoped"
        self._calls.append(("install", self.__dict__["name"], tenant_ctx.tenant_id))
        # Prove hook writes participate in the enable transaction: the
        # failure test rolls this marker back with the tenant_module rows.
        # Only touch the marker table when the test created it: a failed
        # statement would abort the surrounding transaction even when the
        # Python error is suppressed.
        if self._use_marker:
            await tenant_ctx.connection.execute(
                "insert into lifecycle_marker (tenant_id, module) values ($1, $2)",
                tenant_ctx.tenant_id,
                self.__dict__["name"],
            )
        if self._fail_install:
            raise RuntimeError(f"boom {self.__dict__['name']}")

    async def on_upgrade(self, tenant_ctx: TenantContext, from_version: str) -> None:
        assert from_version, "from_version must be provided"
        connection = tenant_ctx.connection
        assert isinstance(connection, TenantConnection), "upgrade hook is not tenant-scoped"
        assert connection.tenant_id == tenant_ctx.tenant_id, "upgrade hook is not tenant-scoped"
        self._calls.append(("upgrade", self.__dict__["name"], tenant_ctx.tenant_id))
        if self._use_marker:
            await tenant_ctx.connection.execute(
                "insert into lifecycle_marker (tenant_id, module) values ($1, $2)",
                tenant_ctx.tenant_id,
                self.__dict__["name"],
            )
        if tenant_ctx.tenant_id in self._fail_upgrade_for:
            raise RuntimeError(f"upgrade boom for {tenant_ctx.tenant_id}")


def _modules_for(
    calls: list[tuple[str, str, UUID]],
    names: tuple[str, ...] = ("lc236_sales", "lc236_inventory", "lc236_bridge"),
    *,
    fail: str | None = None,
    fail_upgrade_for: set[UUID] | None = None,
    reinstall: str | None = None,
    use_marker: bool = False,
) -> dict[str, Module]:
    modules: dict[str, Module] = {}
    for name in names:
        modules[name] = RecordingModule(
            name,
            calls,
            fail_install=(name == fail),
            fail_upgrade_for=fail_upgrade_for,
            reinstall=(name == reinstall),
            use_marker=use_marker,
        )
    return modules


async def _connect() -> asyncpg.Connection:
    try:
        return await asyncpg.connect(ADMIN_DSN)
    except (OSError, asyncpg.PostgresError) as exc:
        pytest.skip(f"no live database: {exc}")


@pytest_asyncio.fixture
async def admin() -> AsyncIterator[asyncpg.Connection]:
    conn = await _connect()
    try:
        yield conn
    finally:
        await conn.close()


@pytest_asyncio.fixture
async def tenants(admin: asyncpg.Connection) -> AsyncIterator[list[UUID]]:
    ids = [uuid.uuid4(), uuid.uuid4()]
    for tenant_id in ids:
        await admin.execute(
            "insert into core.tenant (id, name, slug) values ($1, $2, $3)",
            tenant_id,
            f"Lifecycle {tenant_id.hex[:8]}",
            f"lc236-{tenant_id.hex[:12]}",
        )
    try:
        yield ids
    finally:
        for tenant_id in ids:
            await admin.execute("delete from meta.tenant_module where tenant_id = $1", tenant_id)
            await admin.execute("delete from core.tenant where id = $1", tenant_id)


async def _enabled(admin: asyncpg.Connection, tenant_id: UUID) -> set[str]:
    rows = await admin.fetch(
        "select module from meta.tenant_module where tenant_id = $1 and state = 'enabled'",
        tenant_id,
    )
    return {str(r["module"]) for r in rows}


async def test_hook_runs_once_on_first_enable(
    admin: asyncpg.Connection,
    tenants: list[UUID],
    scratch_manifests: dict[str, ModuleManifest],
) -> None:
    """First enable runs on_install; re-enable after disable does not."""
    calls: list[tuple[str, str, UUID]] = []
    modules = _modules_for(calls)
    tenant_id = tenants[0]
    plan = plan_enable({"lc236_sales"}, set(), scratch_manifests)
    async with record_published(ADMIN_DSN, "meta_changed") as published:
        outcome = await apply_enable_plan(admin, tenant_id=tenant_id, plan=plan, modules=modules)
        # Enablement reshapes the tenant's metadata: one eviction after commit.
        await published.wait_for(_tenant_scope(tenant_id))
        assert len(await published.settle()) == 1
    assert set(outcome.enabled) == {"lc236_sales"}
    assert {name for _, name, _ in calls} == {"lc236_sales"}
    assert await _enabled(admin, tenant_id) == {"lc236_sales"}

    # Re-enabling an already-enabled module plans nothing and runs no hook.
    again = plan_enable({"lc236_sales"}, {"lc236_sales"}, scratch_manifests)
    assert again.to_enable == ()
    calls.clear()
    outcome2 = await apply_enable_plan(admin, tenant_id=tenant_id, plan=again, modules=modules)
    assert outcome2.installed_first_time == ()
    assert calls == []

    # Disable keeps data; re-enable does not run on_install again.
    disable = plan_disable("lc236_sales", {"lc236_sales"}, scratch_manifests)
    async with record_published(ADMIN_DSN, "meta_changed") as published:
        await apply_disable_plan(admin, tenant_id=tenant_id, plan=disable)
        await published.wait_for(_tenant_scope(tenant_id))
    assert await _enabled(admin, tenant_id) == set()
    re_plan = plan_enable({"lc236_sales"}, set(), scratch_manifests)
    assert re_plan.to_enable == ("lc236_sales",)
    calls.clear()
    await apply_enable_plan(admin, tenant_id=tenant_id, plan=re_plan, modules=modules)
    assert calls == [], "re-enable must not run on_install (data was kept)"
    assert await _enabled(admin, tenant_id) == {"lc236_sales"}


async def test_reinstall_on_enable_runs_again(
    admin: asyncpg.Connection,
    tenants: list[UUID],
    scratch_manifests: dict[str, ModuleManifest],
) -> None:
    """Modules opting into ``reinstall_on_enable`` run the hook on re-enable."""
    calls: list[tuple[str, str, UUID]] = []
    modules = _modules_for(calls, reinstall="lc236_sales")
    tenant_id = tenants[0]
    plan = plan_enable({"lc236_sales"}, set(), scratch_manifests)
    await apply_enable_plan(admin, tenant_id=tenant_id, plan=plan, modules=modules)
    assert len([c for c in calls if c[1] == "lc236_sales"]) == 1
    disable = plan_disable("lc236_sales", {"lc236_sales"}, scratch_manifests)
    await apply_disable_plan(admin, tenant_id=tenant_id, plan=disable)
    calls.clear()
    re_plan = plan_enable({"lc236_sales"}, set(), scratch_manifests)
    outcome = await apply_enable_plan(admin, tenant_id=tenant_id, plan=re_plan, modules=modules)
    assert outcome.installed_first_time == ("lc236_sales",)
    assert [c[1] for c in calls] == ["lc236_sales"]


async def test_hook_failure_rolls_back_everything(
    admin: asyncpg.Connection,
    tenants: list[UUID],
    scratch_manifests: dict[str, ModuleManifest],
) -> None:
    """A failing hook leaves nothing enabled and names the module."""
    calls: list[tuple[str, str, UUID]] = []
    modules = _modules_for(calls, fail="lc236_sales", use_marker=True)
    tenant_id = tenants[0]
    await admin.execute(
        "create temp table if not exists lifecycle_marker (tenant_id uuid, module text)"
        " on commit preserve rows"
    )
    await admin.execute("delete from lifecycle_marker")
    plan = plan_enable({"lc236_sales"}, set(), scratch_manifests)
    with pytest.raises(ModuleActivationError, match="lc236_sales"):
        await apply_enable_plan(admin, tenant_id=tenant_id, plan=plan, modules=modules)
    assert await _enabled(admin, tenant_id) == set()
    markers = await admin.fetch("select * from lifecycle_marker")
    assert list(markers) == [], "hook writes roll back with the enable"
    # The failing hook ran (and its dependency ran first) before rollback.
    assert [name for _, name, _ in calls] == ["lc236_sales"]


async def test_hooks_run_in_dependency_order(
    admin: asyncpg.Connection,
    tenants: list[UUID],
    scratch_manifests: dict[str, ModuleManifest],
) -> None:
    """Dependencies install before dependents (sales, inventory, bridge)."""
    calls: list[tuple[str, str, UUID]] = []
    modules = _modules_for(calls)
    tenant_id = tenants[0]
    plan = plan_enable({"lc236_sales", "lc236_inventory"}, set(), scratch_manifests)
    # Both together trigger the auto-installed bridge.
    assert "lc236_bridge" in plan.to_enable
    await apply_enable_plan(admin, tenant_id=tenant_id, plan=plan, modules=modules)
    order = [name for _, name, _ in calls]
    assert order.index("lc236_sales") < order.index("lc236_bridge")
    assert order.index("lc236_inventory") < order.index("lc236_bridge")


async def test_upgrade_runs_per_tenant_and_keeps_going(
    admin: asyncpg.Connection,
    tenants: list[UUID],
    scratch_manifests: dict[str, ModuleManifest],
) -> None:
    """on_upgrade runs once per enabled tenant; one failure skips only that tenant."""
    del scratch_manifests  # manifests only plan enables; upgrades take tenants directly.
    calls: list[tuple[str, str, UUID]] = []
    failing = tenants[0]
    modules = _modules_for(calls, fail_upgrade_for={failing}, use_marker=True)
    module = modules["lc236_sales"]
    await admin.execute(
        "create temp table if not exists lifecycle_marker (tenant_id uuid, module text)"
        " on commit preserve rows"
    )
    await admin.execute("delete from lifecycle_marker")
    # Both tenants have the module enabled (upgrade only touches enabled).
    for tenant_id in tenants:
        await admin.execute(
            "insert into meta.tenant_module (tenant_id, module, state)"
            " values ($1, 'lc236_sales', 'enabled')"
            " on conflict (tenant_id, module) do update set state = 'enabled',"
            " updated_at = now()",
            tenant_id,
        )
    outcomes = await run_upgrade_for_tenants(
        admin, module=module, from_version="1.0.0", tenant_ids=list(tenants)
    )
    assert [o.tenant_id for o in outcomes] == tenants
    assert [o.ok for o in outcomes] == [False, True]
    assert "lc236_sales" in (outcomes[0].error or "")
    # Successful tenant committed its marker; the failed one rolled back.
    rows = await admin.fetch("select tenant_id from lifecycle_marker")
    assert {UUID(str(r["tenant_id"])) for r in rows} == {tenants[1]}
    # Both tenants attempted the hook (isolation: each saw its own tenant).
    assert {tid for _, _, tid in calls} == set(tenants)


class _LeakingModule(Module):
    """Its hooks fail on a row that breaks a constraint."""

    name = "lc403_leaks"

    async def on_install(self, tenant_ctx: TenantContext) -> None:
        await tenant_ctx.connection.execute(
            "insert into events.schedule_state (tenant_id, schedule)"
            " values ($1, 'Jane Roe' || repeat('x', 300))",
            tenant_ctx.tenant_id,
        )

    async def on_upgrade(self, tenant_ctx: TenantContext, from_version: str) -> None:
        await self.on_install(tenant_ctx)


async def test_a_failing_hook_reports_no_row_values(
    admin: asyncpg.Connection, tenants: list[UUID]
) -> None:
    """The message reaches the API's answer, the platform job and the CLI (issue #403)."""
    module = _LeakingModule()
    plan = plan_enable({module.name}, set(), {module.name: _manifest(module.name)})
    with pytest.raises(ModuleActivationError) as raised:
        await apply_enable_plan(
            admin, tenant_id=tenants[0], plan=plan, modules={module.name: module}
        )
    (outcome,) = await run_upgrade_for_tenants(
        admin, module=module, from_version="1.0.0", tenant_ids=[tenants[0]]
    )

    for text in (str(raised.value), outcome.error or ""):
        assert "ck_schedule_state_schedule_length" in text
        assert "Jane" not in text


async def test_hook_only_sees_its_own_tenant(
    admin: asyncpg.Connection,
    tenants: list[UUID],
    scratch_manifests: dict[str, ModuleManifest],
) -> None:
    """Each hook's context carries its own tenant id, never another's."""
    calls: list[tuple[str, str, UUID]] = []
    modules = _modules_for(calls)
    for tenant_id in tenants:
        plan = plan_enable({"lc236_sales"}, set(), scratch_manifests)
        await apply_enable_plan(admin, tenant_id=tenant_id, plan=plan, modules=modules)
    by_tenant: dict[UUID, list[str]] = {}
    for _kind, name, tid in calls:
        by_tenant.setdefault(tid, []).append(name)
    assert set(by_tenant) == set(tenants)
    for tid, names in by_tenant.items():
        assert set(names) == {"lc236_sales"}, f"tenant {tid} saw {names}"


async def test_cli_enable_goes_through_service(
    admin: asyncpg.Connection,
    tenants: list[UUID],
    scratch_manifests: dict[str, ModuleManifest],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``erp tenant enable`` applies via the activation service (hook runs)."""
    from erp_cli import tenant as tenant_cli

    calls: list[tuple[str, str, UUID]] = []
    modules = _modules_for(calls)
    monkeypatch.setattr(tenant_cli, "_module_instances", lambda: modules)
    monkeypatch.setattr(tenant_cli, "manifests_or_error", lambda _root: dict(scratch_manifests))

    async def _fake_installed(conn: asyncpg.Connection) -> set[str]:
        _ = conn
        return {"lc236_sales", "lc236_inventory", "lc236_bridge"}

    monkeypatch.setattr(tenant_cli, "_installed_names", _fake_installed)
    tenant_id = tenants[0]
    row = await admin.fetchrow("select slug from core.tenant where id = $1", tenant_id)
    slug = str(row["slug"])
    async with record_published(ADMIN_DSN, "meta_changed") as published:
        plan, newly = await tenant_cli._enable_flow(ADMIN_DSN, slug, ["lc236_sales"], preview=False)
        await published.wait_for(_tenant_scope(tenant_id))
    assert set(plan) == {"lc236_sales"}
    assert set(newly) == {"lc236_sales"}
    assert {name for _, name, _ in calls} == {"lc236_sales"}
    assert await _enabled(admin, tenant_id) == {"lc236_sales"}


async def test_apps_api_enable_goes_through_service(
    admin: asyncpg.Connection,
    tenants: list[UUID],
    scratch_manifests: dict[str, ModuleManifest],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The Apps API enable route runs hooks via the activation service."""
    import erp_api.modules as api_modules
    from erp_api.module_routers import kernel_app_route_paths
    from erp_core.deps import RequestContext

    calls: list[tuple[str, str, UUID]] = []
    modules = _modules_for(calls)
    monkeypatch.setattr(api_modules, "_load_module_instances", lambda: modules)
    # The route builds the kernel app once per process, with the installed
    # modules: do it while their manifests (and dependencies) are still found.
    kernel_app_route_paths()
    modules_dir = tmp_path / "api236"
    modules_dir.mkdir()
    for name, manifest in scratch_manifests.items():
        (modules_dir / name).mkdir()
        (modules_dir / name / "module.yaml").write_text(
            f"name: {manifest.name}\ntitle: {manifest.name}\nversion: 1.0.0\n"
            + (f"depends: [{', '.join(manifest.depends)}]\n" if manifest.depends else "")
            + ("auto_install: true\n" if manifest.auto_install else "")
        )
    monkeypatch.setenv("JUSTERP_MODULES_DIR", str(modules_dir))
    for name in ("lc236_sales", "lc236_inventory", "lc236_bridge"):
        await admin.execute(
            "insert into meta.installed_module (name, version, state)"
            " values ($1, '1.0.0', 'installed')"
            " on conflict (name) do update set state = 'installed', updated_at = now()",
            name,
        )
    tenant_id = tenants[0]
    ctx = RequestContext(
        user_id=str(uuid.uuid4()),
        tenant_id=str(tenant_id),
        roles=("Tenant Admin",),
        platform_admin=False,
        principal_type="user",
        scopes=(),
    )
    tx = SimpleNamespace(connection=admin)
    try:
        async with record_published(ADMIN_DSN, "meta_changed") as published:
            result = await api_modules.enable_module(
                "lc236_sales",
                api_modules.EnableRequest(preview=False),
                ctx,
                tx,  # type: ignore[arg-type]
            )
            await published.wait_for(_tenant_scope(tenant_id))
    finally:
        for name in ("lc236_sales", "lc236_inventory", "lc236_bridge"):
            await admin.execute("delete from meta.installed_module where name = $1", name)
    assert set(result.to_enable) == {"lc236_sales"}
    assert {name for _, name, _ in calls} == {"lc236_sales"}
    assert await _enabled(admin, tenant_id) == {"lc236_sales"}


async def test_config_apply_goes_through_service(
    admin: asyncpg.Connection, tenants: list[UUID]
) -> None:
    """Config-as-code ``modules`` apply enables via the service (hook runs)."""
    from erp_core.config_kinds import ApplyContext, get_config_kind

    calls: list[tuple[str, str, UUID]] = []
    modules = _modules_for(calls, names=("lc236_sales",))
    tenant_id = tenants[0]
    await admin.execute(
        "insert into meta.installed_module (name, version, state)"
        " values ('lc236_sales', '1.0.0', 'installed')"
        " on conflict (name) do update set state = 'installed', updated_at = now()"
    )
    kind = get_config_kind("modules")
    try:
        ctx = ApplyContext(connection=admin, tenant_id=tenant_id, modules=modules)
        async with record_published(ADMIN_DSN, "meta_changed") as published:
            outcome = await kind.apply_item(ctx, {"module": "lc236_sales"}, "create")
            await published.wait_for(_tenant_scope(tenant_id))
        assert outcome == "created", outcome
        assert {name for _, name, _ in calls} == {"lc236_sales"}
        assert await _enabled(admin, tenant_id) >= {"lc236_sales"}
    finally:
        await admin.execute("delete from meta.installed_module where name = 'lc236_sales'")


async def test_fetch_enabled_tenant_ids(admin: asyncpg.Connection, tenants: list[UUID]) -> None:
    """The upgrade tenant list is exactly the enabled set."""
    for tenant_id in tenants:
        await admin.execute(
            "insert into meta.tenant_module (tenant_id, module, state)"
            " values ($1, 'lc236_sales', 'enabled')"
            " on conflict (tenant_id, module) do update set state = 'enabled',"
            " updated_at = now()",
            tenant_id,
        )
    ids = await fetch_enabled_tenant_ids(admin, "lc236_sales")
    assert set(ids) == set(tenants)


def test_no_direct_tenant_module_inserts_outside_service() -> None:
    """Only the activation service writes ``meta.tenant_module`` rows."""
    roots = [
        Path(__file__).resolve().parents[2] / "src" / "erp_core",
        Path(__file__).resolve().parents[3] / "apps" / "api" / "src",
        Path(__file__).resolve().parents[3] / "tools" / "erp-cli" / "src",
    ]
    offenders: list[str] = []
    for root in roots:
        for path in root.rglob("*.py"):
            text = path.read_text()
            # The service is the single writer; tests seed their own rows.
            if "insert into meta.tenant_module" in text.lower() and path.name != "lifecycle.py":
                offenders.append(str(path))
    assert offenders == [], f"direct inserts outside the service: {offenders}"
