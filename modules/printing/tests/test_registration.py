"""Printing module registration tests (issue #51, ARCHITECTURE.md §9.4).

Pins what the platform discovers without importing the module: the
``erp.modules`` entry point resolves to a module named ``printing``
that registers the API router under ``/api/v1/m/printing``, the
``printing.render_pdf`` event handler for the worker, and the
``printing.render`` feature. Pure tests: no database needed.
"""

from __future__ import annotations

from erp_core.events import discover_event_handlers
from erp_core.jobs import discover_jobs


def test_entry_point_resolves_to_printing_module() -> None:
    from importlib.metadata import entry_points

    found = [
        entry_point
        for entry_point in entry_points(group="erp.modules")
        if entry_point.name == "printing"
    ]
    assert len(found) == 1
    assert found[0].value == "erp_printing:module"
    assert found[0].load().name == "printing"


def test_worker_handler_is_discoverable() -> None:
    from erp_printing import jobs

    handlers = discover_event_handlers(jobs)
    assert [(spec.event_type, fn.__name__) for spec, fn in handlers] == [
        ("printing.render_requested", "render_pdf"),
        ("printing.batch_requested", "render_batch"),
    ]
    spec = handlers[0][0]
    assert spec.timeout_seconds == 300.0
    # Rendering is handed to the worker through the outbox. The jobs are the
    # scheduled clean-up of prints that nothing ends and of what failed ones left.
    assert {spec.name for spec, _fn in discover_jobs(jobs)} == {
        "printing.delete_leftovers",
        "printing.end_overdue_prints",
    }


def test_router_paths_are_relative() -> None:
    from erp_printing import api

    paths = sorted({route.path for route in api.router.routes if hasattr(route, "path")})
    assert "/formats" in paths
    assert "/formats/{format_id}/render" in paths
    assert "/formats/{format_id}/preview" in paths
    assert "/jobs/{job_id}" in paths
    assert "/formats/fields" in paths
    assert "/formats/{format_id}/versions" in paths
    assert "/formats/{format_id}/html" in paths
    assert "/logs" in paths
    assert "/lists/render" in paths
    assert "/batches/render" in paths
    assert "/batches/{batch_id}" in paths


def test_module_provides_render_feature_and_routes() -> None:
    from erp_printing import module

    assert module.name == "printing"
    registrations: list[tuple[str, object]] = []
    handlers: list[tuple[str, object]] = []

    class Routers:
        def add(self, router: object, **kwargs: object) -> None:
            registrations.append(("router", router))

    class Jobs:
        def load(self, source: object) -> None:
            from erp_core.events import discover_event_handlers as discover

            handlers.extend(("handler", fn) for _spec, fn in discover(source))

    class Features:
        def __init__(self) -> None:
            self.provided: list[str] = []

        def provide(self, feature: str, *args: object, **kwargs: object) -> None:
            self.provided.append(feature)

    provided = Features()

    class Services:
        def __init__(self) -> None:
            self.provided: dict[str, object] = {}

        def provide(self, name: str, impl: object, **kwargs: object) -> None:
            self.provided[name] = impl

    services = Services()
    hooks: list[tuple[str, str]] = []

    class Hooks:
        def register(self, entity_key: str, event: str, fn: object) -> None:
            hooks.append((entity_key, event))

    offered: list[object] = []

    class Ctx:
        routers = Routers()
        jobs = Jobs()
        features = provided

        class files:  # noqa: N801 the name of the attribute
            @staticmethod
            def provide(source: object) -> None:
                offered.append(source)

    Ctx.services = services  # type: ignore[attr-defined]
    Ctx.hooks = Hooks()  # type: ignore[attr-defined]
    module.register(Ctx())  # type: ignore[arg-type]
    assert len(offered) == 1  # For the page "My files".
    assert len(registrations) == 1
    assert len(handlers) == 2
    # The generic record API checks the templates of a format too, and writes no jobs.
    assert hooks == [
        ("printing.PrintFormat", "validate"),
        ("printing.PrintJob", "before_insert"),
        ("printing.PrintJob", "before_update"),
        ("printing.PrintJob", "before_delete"),
    ]
    assert provided.provided == ["printing.render", "printing.end_waiting", "printing.formats"]
    # Other modules seed their default formats through this service.
    assert hasattr(services.provided["printing.formats"], "ensure_defaults")
