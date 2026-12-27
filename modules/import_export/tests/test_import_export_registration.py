"""Import/export module registration tests (issue #223, ARCHITECTURE.md §9.4).

Pins what the platform discovers without importing the module: the
``erp.modules`` entry point resolves to a module named ``import_export``
that registers the API router with relative transfer paths and provides
the four transfer features. Pure tests: no database needed.
"""

from __future__ import annotations


def test_entry_point_resolves_to_import_export_module() -> None:
    from importlib.metadata import entry_points

    found = [
        entry_point
        for entry_point in entry_points(group="erp.modules")
        if entry_point.name == "import_export"
    ]
    assert len(found) == 1
    assert found[0].value == "erp_import_export:module"
    assert found[0].load().name == "import_export"


def test_router_paths_are_relative() -> None:
    from erp_import_export import api

    paths = {route.path for route in api.router.routes if hasattr(route, "path")}
    assert {
        "/import/{entity}",
        "/import/{entity}/{job_id}/run",
        "/import/{entity}/{job_id}",
        "/import/{entity}/{job_id}/errors",
        "/export/{entity}",
        "/export/{entity}/{job_id}",
        "/export/{entity}/{job_id}/download",
    } <= paths
    assert not any(path.startswith("/api/v1") for path in paths)


def test_module_provides_transfer_features_and_routes() -> None:
    from erp_import_export import jobs, module

    assert module.name == "import_export"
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

    loaded: list[object] = []

    class Jobs:
        def load(self, source: object) -> None:
            loaded.append(source)

    offered: list[object] = []

    class Ctx:
        routers = Routers()
        jobs = Jobs()
        features = provided

        class files:  # noqa: N801 the name of the attribute
            @staticmethod
            def provide(source: object) -> None:
                offered.append(source)

    module.register(Ctx())  # type: ignore[arg-type]
    assert len(offered) == 1  # For the page "My files".
    assert len(registrations) == 1
    assert loaded == [jobs]  # The clean-up of expired files.
    assert provided.provided == [
        "import.csv",
        "import.xlsx",
        "export.csv",
        "export.xlsx",
        "import_export.forget_files",
    ]


def test_manifest_declares_features_and_prefix() -> None:
    from pathlib import Path

    from erp_core.modules.manifest import load_manifest

    manifest = load_manifest(Path(__file__).resolve().parents[1] / "module.yaml")
    assert manifest.name == "import_export"
    assert manifest.api_prefix == "/api/v1/import_export"
    assert set(manifest.provides_features) == {
        "import.csv",
        "import.xlsx",
        "export.csv",
        "export.xlsx",
        "import_export.forget_files",
    }
