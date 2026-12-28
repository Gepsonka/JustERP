"""Compliance module registration tests (issue #71, ARCHITECTURE.md section 9.4).

Pins what the platform discovers without importing the module: the
``erp.modules`` entry point resolves to a module named ``compliance``
that registers the API router, the retention schedule, and the
``compliance.export`` / ``compliance.anonymization`` features. Pure
tests: no database needed.
"""

from __future__ import annotations

from erp_core.jobs import discover_jobs, discover_schedules


def test_entry_point_resolves_to_compliance_module() -> None:
    from importlib.metadata import entry_points

    found = [
        entry_point
        for entry_point in entry_points(group="erp.modules")
        if entry_point.name == "compliance"
    ]
    assert len(found) == 1
    assert found[0].value == "erp_compliance:module"
    assert found[0].load().name == "compliance"


def test_router_paths_are_relative() -> None:
    from erp_compliance import api

    paths = sorted({route.path for route in api.router.routes if hasattr(route, "path")})
    assert "/exports" in paths
    assert "/exports/{job_id}" in paths
    assert "/exports/{job_id}/run" in paths
    assert "/exports/{job_id}/cancel" in paths
    assert "/exports/{job_id}/download" in paths
    assert "/anonymizations/preview" in paths
    assert "/anonymizations/execute" in paths
    assert "/anonymizations/{run_id}" in paths
    assert "/anonymizations/{run_id}/cancel" in paths
    assert "/anonymizations/log/entries" in paths


def test_module_provides_features_and_schedules() -> None:
    from erp_compliance import jobs, module

    assert module.name == "compliance"
    registrations: list[tuple[str, object]] = []

    class Routers:
        def add(self, router: object, **kwargs: object) -> None:
            registrations.append(("router", router))

    class Jobs:
        def __init__(self) -> None:
            self.loaded: list[object] = []

        def load(self, source: object) -> None:
            from erp_core.jobs import discover_jobs as _discover

            self.loaded.append(source)
            registrations.extend(("job", fn) for _spec, fn in _discover(source))

    class Features:
        def __init__(self) -> None:
            self.provided: list[str] = []

        def provide(self, feature: str, *args: object, **kwargs: object) -> None:
            self.provided.append(feature)

    jobs_loader = Jobs()
    provided = Features()

    class Ctx:
        routers = Routers()
        jobs = jobs_loader
        features = provided

    module.register(Ctx())  # type: ignore[arg-type]
    assert registrations[0][0] == "router"
    assert sorted(provided.provided) == ["compliance.anonymization", "compliance.export"]
    assert [(spec.name, fn.__name__) for spec, fn in discover_schedules(jobs)] == [
        ("compliance.purge_expired", "purge_expired"),
        ("compliance.erase_kept_records", "erase_kept_records"),
    ]
    # ``@scheduled`` stamps a job spec too (the scheduler enqueues it).
    assert [(spec.name, fn.__name__) for spec, fn in discover_jobs(jobs)] == [
        ("compliance.purge_expired", "purge_expired"),
        ("compliance.erase_kept_records", "erase_kept_records"),
    ]
