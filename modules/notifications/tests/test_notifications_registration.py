"""Notifications module registration tests (issue #225, ARCHITECTURE.md §9.4).

Pins what the platform discovers without importing the module: the
``erp.modules`` entry point resolves to a module named ``notifications``
that registers the API router with relative inbox paths and provides
the three notification features. Pure tests: no database needed.
"""

from __future__ import annotations


def test_entry_point_resolves_to_notifications_module() -> None:
    from importlib.metadata import entry_points

    found = [
        entry_point
        for entry_point in entry_points(group="erp.modules")
        if entry_point.name == "notifications"
    ]
    assert len(found) == 1
    assert found[0].value == "erp_notifications:module"
    assert found[0].load().name == "notifications"


def test_router_paths_are_relative() -> None:
    from erp_notifications import api

    paths = {route.path for route in api.router.routes if hasattr(route, "path")}
    assert {
        "",
        "/unread-count",
        "/email-preference",
        "/read-all",
        "/{notification_id}/read",
        "/{notification_id}",
    } <= paths
    assert not any(path.startswith("/api/v1") for path in paths)


def test_module_provides_notification_features_and_routes() -> None:
    from erp_notifications import module

    assert module.name == "notifications"
    registrations: list[tuple[str, object]] = []
    provided: list[str] = []

    class Routers:
        def add(self, router: object, **kwargs: object) -> None:
            registrations.append(("router", router))

    class Features:
        def provide(self, feature: str, *args: object, **kwargs: object) -> None:
            provided.append(feature)

    class Hooks:
        def register(self, *args: object, **kwargs: object) -> object:
            return None

    class Jobs:
        def load(self, source: object) -> None:
            registrations.append(("jobs", source))

    class Ctx:
        routers = Routers()
        features = Features()
        hooks = Hooks()
        jobs = Jobs()

    module.register(Ctx())  # type: ignore[arg-type]
    assert len([kind for kind, _ in registrations if kind == "router"]) == 1
    assert provided == ["notifications.send", "notifications.inbox", "notifications.email"]


def test_manifest_declares_features_and_prefix() -> None:
    from pathlib import Path

    from erp_core.modules.manifest import load_manifest

    manifest = load_manifest(Path(__file__).resolve().parents[1] / "module.yaml")
    assert manifest.name == "notifications"
    assert manifest.api_prefix == "/api/v1/notifications"
    assert set(manifest.provides_features) == {
        "notifications.send",
        "notifications.inbox",
        "notifications.email",
    }
