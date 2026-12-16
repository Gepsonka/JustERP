"""Strict-absence proof for the notifications module (issue #225, §9.11).

A minimal boot (kernel only: no module registrations) serves no
notification route and registers no notification job, schedule, event
handler or hook; with the notifications module registered, all of them
exist. In-memory only (no database): the tables are covered by the
module migration running on ``erp modules install`` and by the
tenant-isolation pgTAP safety net.
"""

from __future__ import annotations

from erp_core.modules.manifest import ModuleManifest
from erp_core.modules.registration import ModuleEntry, register_modules
from erp_core.testing import create_app
from erp_notifications import NotificationsModule


def _entries(*names: str) -> dict[str, ModuleEntry]:
    modules = {"notifications": NotificationsModule()}
    return {
        name: ModuleEntry(
            manifest=ModuleManifest(name=name, version="0"),
            module=modules[name],
        )
        for name in names
    }


async def test_minimal_boot_registers_no_notification_trace() -> None:
    """Kernel-only registration: no routers, jobs, handlers or hooks."""
    result = await register_modules(_entries())
    assert result.routers == ()
    assert result.jobs == ()
    assert result.scheduled == ()
    assert result.handlers == ()
    assert list(result.hooks.all_functions()) == []


async def test_notifications_module_registers_its_surface() -> None:
    """With the module: routes, send/prune jobs, schedules and hooks."""
    result = await register_modules(_entries("notifications"))
    assert len(result.routers) == 1
    assert result.routers[0].module == "notifications"
    assert {job.name for job in result.jobs} == {
        "notifications.send_email",
        "notifications.prune",
    }
    assert [item.name for item in result.scheduled] == ["notifications.prune"]
    assert len(result.hooks.all_functions()) == 5
    provided = set(result.features.features())
    assert {"notifications.send", "notifications.inbox", "notifications.email"} <= provided


def test_minimal_app_serves_no_notification_route() -> None:
    """An app with no module registrations exposes no notification path."""
    app = create_app(module_routers=())
    paths = {
        str(route.path)
        for route in app.routes
        if hasattr(route, "path") and "notification" in str(route.path).lower()
    }
    assert paths == set()


def test_notifications_module_serves_stable_paths() -> None:
    """The module router declares the stable inbox paths (relative)."""
    from erp_notifications.api import router

    paths = {route.path for route in router.routes if hasattr(route, "path")}
    assert {
        "",
        "/unread-count",
        "/email-preference",
        "/read-all",
        "/{notification_id}/read",
        "/{notification_id}",
    } <= paths


def test_kernel_packages_contain_no_notification_reference() -> None:
    """The kernel never names the module (like the import_export grep test)."""
    import subprocess
    from pathlib import Path

    repo = Path(__file__).resolve().parents[3]
    kernel_roots = [
        repo / "packages" / "erp-core" / "src" / "erp_core",
        repo / "apps" / "api" / "src" / "erp_api",
        repo / "apps" / "worker" / "src" / "erp_worker",
    ]
    # Allowed: the feature id string `notifications.send/inbox/email` in the
    # kernel's comment mention path (a feature call, never an import), plus
    # the word in unrelated contexts (e.g. metadata compiler comments).
    # Forbidden: importing the module package or naming its tables/entity.
    forbidden = ("erp_notifications", "notifications.notification", "notifications.Notification")
    for root in kernel_roots:
        out = subprocess.run(
            ["grep", "-rn", "notifications", str(root), "--include=*.py"],
            capture_output=True,
            text=True,
            check=False,
        ).stdout
        for line in out.splitlines():
            # The feature-call site in comments.py is the sanctioned use.
            if "notifications.send" in line or "notifications.inbox" in line:
                continue
            for needle in forbidden:
                assert needle not in line, f"kernel references module: {line.strip()}"
