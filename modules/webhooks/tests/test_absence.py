"""Strict-absence proof for the webhooks module (issue #222, §9.11).

A minimal boot (kernel only: no module registrations) serves no webhook
route and registers no webhook job, schedule, event handler or hook;
with the webhooks module registered, all of them exist. In-memory only
(no database): the tables are covered by the module migration running on
``erp modules install`` and by the tenant-isolation pgTAP safety net.
"""

from __future__ import annotations

from erp_api.main import create_app
from erp_core.modules.core import CoreModule
from erp_core.modules.manifest import ModuleManifest
from erp_core.modules.registration import ModuleEntry, register_modules
from erp_webhooks import WebhooksModule


def _entries(*names: str) -> dict[str, ModuleEntry]:
    modules = {"core": CoreModule(), "webhooks": WebhooksModule()}
    return {
        name: ModuleEntry(
            manifest=ModuleManifest(name=name, version="0"),
            module=modules[name],
        )
        for name in names
    }


async def test_minimal_boot_registers_no_webhook_trace() -> None:
    """Kernel-only registration: no routers, jobs, handlers or hooks."""
    result = await register_modules(_entries("core"))
    assert result.routers == ()
    assert result.jobs == ()
    assert result.scheduled == ()
    assert result.handlers == ()
    assert [fn for fn in result.hooks.all_functions()] == []


async def test_webhooks_module_registers_its_surface() -> None:
    """With the module: routes, deliver/prune jobs, fan-out and hooks."""
    result = await register_modules(_entries("core", "webhooks"))
    assert len(result.routers) == 1
    assert result.routers[0].module == "webhooks"
    assert {job.name for job in result.jobs} == {"webhooks.deliver", "webhooks.prune"}
    assert [item.name for item in result.scheduled] == ["webhooks.prune"]
    assert [item.event_type for item in result.handlers] == ["*"]
    assert [item.module for item in result.handlers] == ["webhooks"]
    assert len(result.hooks.all_functions()) == 5


def test_minimal_app_serves_no_webhook_route() -> None:
    """An app with no module registrations exposes no webhook path."""
    app = create_app(module_routers=())
    paths = {
        route.path
        for route in app.routes
        if hasattr(route, "path") and "webhook" in str(route.path)
    }
    assert paths == set()


def test_webhooks_module_serves_stable_paths() -> None:
    """The module router declares the stable admin paths (relative)."""
    from erp_webhooks.api import router

    paths = {route.path for route in router.routes if hasattr(route, "path")}
    assert {
        "/event-types",
        "/subscriptions",
        "/subscriptions/{subscription_id}/secret/rotate",
        "/subscriptions/{subscription_id}/test",
        "/subscriptions/{subscription_id}/deliveries",
        "/deliveries/{delivery_id}/redeliver",
    } <= paths
