"""Registration and strict-absence tests for the reporting module (issue #53).

Pins what the platform discovers without importing the module: the
``erp.modules`` entry point resolves to a module named ``reporting``
that registers one relative API router and provides the four reporting
features. A minimal boot (kernel only) carries no reporting trace.
Pure tests: no database needed.
"""

from __future__ import annotations


def test_entry_point_resolves_to_reporting_module() -> None:
    from importlib.metadata import entry_points

    found = [
        entry_point
        for entry_point in entry_points(group="erp.modules")
        if entry_point.name == "reporting"
    ]
    assert len(found) == 1
    assert found[0].value == "erp_reporting:module"
    assert found[0].load().name == "reporting"


def test_router_paths_are_relative() -> None:
    from erp_reporting import api

    paths = {route.path for route in api.router.routes if hasattr(route, "path")}
    assert {
        "/reports/query",
        "/reports/validate",
        "/run/builder",
        "/run/query/{key:path}",
        "/run/report/{report_id}",
        "/runs",
        "/runs/{run_id}",
        "/runs/{run_id}/download",
        "/dashboards/{dashboard_id}",
        "/dashboards/{dashboard_id}/run",
    } <= paths
    assert not any(path.startswith("/api/v1") for path in paths)


def test_module_provides_reporting_features_and_routes() -> None:
    from erp_reporting import module

    assert module.name == "reporting"
    registrations: list[tuple[str, object]] = []

    class Routers:
        def add(self, router: object, **kwargs: object) -> None:
            registrations.append(("router", router))

    class Features:
        def __init__(self) -> None:
            self.provided: dict[str, object] = {}

        # NOTE: the stub mirrors the real ``BoundFeatures.provide``
        # signature exactly (``check`` is keyword-only there): a probe
        # with the wrong signature must fail this test, not the stub.
        def provide(
            self,
            feature: str,
            fn: object = None,
            *,
            check: object = None,
            **kwargs: object,
        ) -> None:
            assert not kwargs, kwargs
            self.provided[feature] = (fn, check)

    provided = Features()

    class Ctx:
        routers = Routers()
        features = provided

        class jobs:
            @staticmethod
            def load(module: object) -> None:
                registrations.append(("jobs", module))

        class hooks:
            @staticmethod
            def register(entity: str, event: str, fn: object) -> None:
                registrations.append((f"hook {entity} {event}", fn))

        class files:
            @staticmethod
            def provide(source: object) -> None:
                registrations.append(("files", source))

    module.register(Ctx())  # type: ignore[arg-type]
    kinds = [kind for kind, _ in registrations]
    assert "router" in kinds
    assert "jobs" in kinds
    assert "hook reporting.Dashboard validate" in kinds
    assert "files" in kinds
    assert {
        "reporting.builder",
        "reporting.query",
        "reporting.dashboards",
        "reporting.export",
    } <= set(provided.provided)
    # The export probe takes the tenant id (like printing's): the
    # feature system calls ``probe(tenant_id)`` and swallows a
    # TypeError as "unavailable", so a wrong signature would
    # silently disable exports. This call fails on a wrong signature.
    _, export_check = provided.provided["reporting.export"]
    assert callable(export_check)
    assert isinstance(export_check("tenant-1"), bool)  # type: ignore[operator]


async def test_minimal_boot_registers_no_reporting_trace() -> None:
    """Kernel-only registration: no routers, jobs, handlers or hooks."""
    from erp_core.modules.registration import register_modules

    result = await register_modules({})
    assert result.routers == ()
    assert result.jobs == ()
    assert result.scheduled == ()
    assert result.handlers == ()
    assert list(result.hooks.all_functions()) == []


def test_minimal_app_serves_no_reporting_route() -> None:
    """An app with no module registrations exposes no reporting path."""
    from erp_core.testing import create_app

    app = create_app(module_routers=())
    paths = {
        str(route.path)
        for route in app.routes
        if hasattr(route, "path") and "reporting" in str(route.path)
    }
    assert paths == set()
