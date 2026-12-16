"""Strict-absence proof for the config_as_code module (issue #224, §9.11).

A minimal boot (kernel only: no module registrations) serves no config
route, registers no config kind contribution, feature, job, schedule,
event handler or hook, and exposes no ``erp config`` CLI group; with the
config_as_code module registered, the router, the two features and the
kind-consuming engine exist. In-memory only (no database).
"""

from __future__ import annotations

from erp_cli.cli import build_cli
from erp_config_as_code import ConfigAsCodeModule
from erp_core.modules.manifest import ModuleManifest
from erp_core.modules.registration import ModuleEntry, register_modules
from erp_core.testing import create_app


def _entries(*names: str) -> dict[str, ModuleEntry]:
    modules = {"config_as_code": ConfigAsCodeModule()}
    return {
        name: ModuleEntry(
            manifest=ModuleManifest(name=name, version="0"),
            module=modules[name],
        )
        for name in names
    }


async def test_minimal_boot_registers_no_config_trace() -> None:
    """Kernel-only registration: no routers, kinds, jobs, handlers or hooks."""
    result = await register_modules(_entries())
    assert result.routers == ()
    assert result.kinds == ()
    assert result.jobs == ()
    assert result.scheduled == ()
    assert result.handlers == ()
    assert list(result.hooks.all_functions()) == []
    assert "config.export" not in result.features.features()
    assert "config.apply" not in result.features.features()


async def test_config_module_registers_its_surface() -> None:
    """With the module: one router, the two features, no kind of its own."""
    result = await register_modules(_entries("config_as_code"))
    assert len(result.routers) == 1
    assert result.routers[0].module == "config_as_code"
    assert result.kinds == ()
    provided = set(result.features.features())
    assert {"config.export", "config.apply"} <= provided
    assert result.jobs == ()
    assert result.scheduled == ()
    assert result.handlers == ()


def test_minimal_app_serves_no_config_route() -> None:
    """An app with no module registrations exposes no config path."""
    app = create_app(module_routers=())
    paths = {
        route.path for route in app.routes if hasattr(route, "path") and "config" in str(route.path)
    }
    assert paths == set()


def test_config_module_serves_stable_paths() -> None:
    """The module router declares the stable config paths (relative)."""
    from erp_config_as_code.api import router

    paths = {route.path for route in router.routes if hasattr(route, "path")}
    assert {"/export", "/plan", "/apply"} <= paths
    assert not any(path.startswith("/api/v1") for path in paths)


def test_minimal_cli_has_no_config_group() -> None:
    """``erp --help`` of a minimal build (no contributions) has no config group."""
    from typer.testing import CliRunner

    result = CliRunner().invoke(build_cli({}), ["--help"])
    assert result.exit_code == 0, result.output
    assert "config" not in result.output


def test_cli_with_config_group_has_config_commands() -> None:
    """With the module's group contributed, ``erp config`` exists."""
    from erp_config_as_code.cli import config_app
    from typer.testing import CliRunner

    result = CliRunner().invoke(build_cli({"config": config_app}), ["config", "--help"])
    assert result.exit_code == 0, result.output
    for command in ("export", "diff", "apply"):
        assert command in result.output
