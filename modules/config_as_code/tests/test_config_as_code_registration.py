"""Config-as-code module registration tests (issue #224, ARCHITECTURE.md §9.4).

Pins what the platform discovers without importing the module: the
``erp.modules`` entry point resolves to a module named ``config_as_code``
that registers the API router with relative config paths and provides
the two config features, and the ``erp.cli`` entry point resolves to the
``config`` command group. Pure tests: no database needed.
"""

from __future__ import annotations


def test_entry_point_resolves_to_config_module() -> None:
    from importlib.metadata import entry_points

    found = [
        entry_point
        for entry_point in entry_points(group="erp.modules")
        if entry_point.name == "config_as_code"
    ]
    assert len(found) == 1
    assert found[0].value == "erp_config_as_code:module"
    assert found[0].load().name == "config_as_code"


def test_cli_entry_point_resolves_to_config_group() -> None:
    from importlib.metadata import entry_points

    found = [
        entry_point for entry_point in entry_points(group="erp.cli") if entry_point.name == "config"
    ]
    assert len(found) == 1
    assert found[0].value == "erp_config_as_code.cli:config_app"
    assert found[0].load().info.name == "config"


def test_router_paths_are_relative() -> None:
    from erp_config_as_code import api

    paths = {route.path for route in api.router.routes if hasattr(route, "path")}
    assert {"/export", "/plan", "/apply"} <= paths
    assert not any(path.startswith("/api/v1") for path in paths)


def test_module_provides_config_features_and_routes() -> None:
    from erp_config_as_code import module

    assert module.name == "config_as_code"
    registrations: list[tuple[str, object]] = []

    class Routers:
        def add(self, router: object, **kwargs: object) -> None:
            registrations.append(("router", router))

    class Features:
        def __init__(self) -> None:
            self.provided: list[str] = []

        def provide(self, feature: str, *args: object, **kwargs: object) -> None:
            self.provided.append(feature)

    provided = Features()

    class Ctx:
        routers = Routers()
        features = provided

    module.register(Ctx())  # type: ignore[arg-type]
    assert len(registrations) == 1
    assert provided.provided == ["config.export", "config.apply"]


def test_manifest_declares_features_and_prefix() -> None:
    from pathlib import Path

    from erp_core.modules.manifest import load_manifest

    manifest = load_manifest(Path(__file__).resolve().parents[1] / "module.yaml")
    assert manifest.name == "config_as_code"
    assert manifest.api_prefix == "/api/v1/config"
    assert set(manifest.provides_features) == {"config.export", "config.apply"}
