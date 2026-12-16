"""Strict-absence proof for the import_export module (issue #223, §9.11).

A minimal boot (kernel only: no module registrations) serves no transfer
route and registers no transfer job, schedule, event handler or hook;
with the import_export module registered, the router and the four
features exist. In-memory only (no database): the tables are covered by
the module migration running on ``erp modules install`` and by the
tenant-isolation pgTAP safety net.
"""

from __future__ import annotations

from erp_core.modules.manifest import ModuleManifest
from erp_core.modules.registration import ModuleEntry, register_modules
from erp_core.testing import create_app
from erp_import_export import ImportExportModule


def _entries(*names: str) -> dict[str, ModuleEntry]:
    modules = {"import_export": ImportExportModule()}
    return {
        name: ModuleEntry(
            manifest=ModuleManifest(name=name, version="0"),
            module=modules[name],
        )
        for name in names
    }


async def test_minimal_boot_registers_no_transfer_trace() -> None:
    """Kernel-only registration: no routers, jobs, handlers or hooks."""
    result = await register_modules(_entries())
    assert result.routers == ()
    assert result.jobs == ()
    assert result.scheduled == ()
    assert result.handlers == ()
    assert list(result.hooks.all_functions()) == []


async def test_import_export_module_registers_its_surface() -> None:
    """With the module: one router and the four transfer features."""
    result = await register_modules(_entries("import_export"))
    assert len(result.routers) == 1
    assert result.routers[0].module == "import_export"
    provided = set(result.features.features())
    assert {"import.csv", "import.xlsx", "export.csv", "export.xlsx"} <= provided


def test_minimal_app_serves_no_transfer_route() -> None:
    """An app with no module registrations exposes no transfer path."""
    app = create_app(module_routers=())
    paths = {
        str(route.path)
        for route in app.routes
        if hasattr(route, "path")
        and (
            str(route.path).startswith("/api/v1/import")
            or str(route.path).startswith("/api/v1/export")
            or "import_export" in str(route.path)
        )
    }
    assert paths == set()


def test_import_export_module_serves_stable_paths() -> None:
    """The module router declares the stable transfer paths (relative)."""
    from erp_import_export.api import router

    paths = {route.path for route in router.routes if hasattr(route, "path")}
    assert {
        "/import/{entity}",
        "/import/{entity}/{job_id}/run",
        "/import/{entity}/{job_id}",
        "/import/{entity}/{job_id}/errors",
        "/export/{entity}",
        "/export/{entity}/{job_id}",
        "/export/{entity}/{job_id}/download",
    } <= paths
