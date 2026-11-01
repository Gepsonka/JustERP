"""Mount module API routers under ``/api/v1/m/{module}`` (issue #32).

Every registered router mounts with router-level dependencies, so a module
author cannot ship a route without them: authentication and tenant
resolution (via :func:`~erp_api.ratelimit.require_rate_limit`, which pulls
the verified :data:`~erp_core.deps.CurrentContext`), a tenant-scoped
transaction (pulled by the author's own ``require_permission`` or, when the
author forgets it, still opened by the enablement guard below), the rate
limit buckets, and the per-tenant enablement check. A request for a module
the tenant has not enabled is a bare ``404`` identical to an unknown path.

A module manifest may additionally declare a stable top-level ``api_prefix``
(issue #222, ``ARCHITECTURE.md`` §9.11; ticket #221 formalizes it with
build-time collision checks and per-module snapshots): its routers then
also mount there with the same guards, so the paths the web client uses
never change. Alias mounts stay in the static OpenAPI schema; the default
``/api/v1/m/{module}`` mounts stay out of it (per-tenant document only).

The per-tenant enablement set is cached for a few seconds: ``register``
runs once per process while ``tenant_module`` changes at runtime, so a
short TTL keeps the lookup to indexed queries without a cross-ticket
invalidation protocol. Tests that flip module state call
:func:`clear_module_enabled_cache`.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import os
from collections.abc import Collection
from typing import Any
from uuid import UUID

from erp_core.deps import CurrentContext, TransactionContext
from erp_core.modules.discovery import discover_modules, load_repo_manifests
from erp_core.modules.manifest import ModuleManifest
from erp_core.modules.registration import ModuleEntry, RouterRegistration, register_modules
from fastapi import Depends, FastAPI, HTTPException
from fastapi.routing import APIRoute, APIRouter

from erp_api.navigation import _modules_dir, enabled_modules_for
from erp_api.ratelimit import require_rate_limit

#: How long one tenant's enabled-module set stays cached (seconds). Short
#: enough that enable/disable flips converge without invalidation traffic.
ENABLED_MODULES_TTL_SECONDS = 5.0

_HTTP_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE"})

_enabled_cache: dict[str, tuple[float, tuple[str, ...]]] = {}


def clear_module_enabled_cache(*, tenant_id: UUID | str | None = None) -> None:
    """Drop cached enablement: everything, or one tenant after a flip in tests."""
    if tenant_id is None:
        _enabled_cache.clear()
    else:
        _enabled_cache.pop(str(tenant_id), None)


async def enabled_modules_cached(tx: TransactionContext, tenant_id: UUID) -> tuple[str, ...]:
    """Enabled modules for the tenant, cached for a few seconds per tenant."""
    now = asyncio.get_running_loop().time()
    hit = _enabled_cache.get(str(tenant_id))
    if hit is not None and hit[0] > now:
        return hit[1]
    enabled = tuple(await enabled_modules_for(tx, tenant_id))
    _enabled_cache[str(tenant_id)] = (
        now + ENABLED_MODULES_TTL_SECONDS,
        enabled,
    )
    return enabled


def require_module_enabled(module: str):  # type: ignore[no-untyped-def]
    """Build the router-level guard: 404 unless the tenant enabled ``module``.

    The ``404`` is a bare :class:`HTTPException` (``{"detail": "Not Found"}``),
    identical to an unknown path — disabled modules leave no hint they exist.
    Takes the same context and transaction as the route itself, so mounting
    the guard also guarantees every module route runs inside the
    tenant-scoped transaction even when the author declares no permission.
    """

    async def _guard(ctx: CurrentContext, tx: TransactionContext) -> None:
        enabled = await enabled_modules_cached(tx, UUID(ctx.tenant_id))
        if module not in enabled:
            raise HTTPException(status_code=404, detail="Not Found")

    _guard.__name__ = f"require_module_enabled_{module}"
    return _guard


def _manifest_api_prefixes() -> dict[str, str]:
    """Stable ``api_prefix`` per module from the repo manifests (issue #222).

    Empty when the checkout ships no manifests (an image without them, or
    tests passing synthetic registrations): those routers mount under
    ``/api/v1/m/{module}`` only. Ticket #221 moves this into the build
    with full collision checks; the mount below only guards duplicates
    and kernel overlaps.
    """
    directory = _modules_dir()
    if directory is None:
        return {}
    try:
        manifests = load_repo_manifests(directory)
    except Exception:
        return {}
    return {
        name: str(manifest.api_prefix)
        for name, manifest in manifests.items()
        if manifest.api_prefix is not None
    }


def _module_route_keys(prefix: str, router: APIRouter) -> set[str]:
    """``"METHOD full-path"`` keys for every route of ``router`` at ``prefix``."""
    keys: set[str] = set()
    for route in router.routes:
        if not isinstance(route, APIRoute):
            continue
        for method in sorted(route.methods or ()):
            if method.upper() in _HTTP_METHODS:
                keys.add(f"{method.upper()} {prefix}{route.path}")
    return keys


def mount_module_routers(
    app: FastAPI, registrations: tuple[RouterRegistration, ...] | list[RouterRegistration]
) -> None:
    """Mount ``registrations`` with the shared context dependencies.

    Routers stay out of the global ``/openapi.json`` (``include_in_schema``)
    — the per-tenant document gains them selectively in
    :mod:`erp_api.openapi_tenant` — and every route is tagged with its
    module name. Routers of a module declaring ``api_prefix`` additionally
    mount there (in schema, same guards); ticket #221 formalizes that
    prefix with build-time checks and per-module snapshots.

    Every mounted module route is recorded on ``app.state.module_route_paths``
    (``"METHOD path"`` strings, both mounts), so the isolation coverage
    gate in ``apps/api/tests/test_isolation.py`` can attribute module
    routes to their owning module instead of the kernel.
    """
    api_prefixes = _manifest_api_prefixes()
    seen_prefixes: dict[str, str] = {}
    module_paths: set[str] = set()
    for registration in registrations:
        guards = [
            Depends(require_rate_limit),
            Depends(require_module_enabled(registration.module)),
        ]
        module_prefix = f"/api/v1/m/{registration.module}{registration.prefix}"
        app.include_router(
            registration.router,
            prefix=module_prefix,
            tags=[registration.module, *registration.tags],
            dependencies=guards,
            include_in_schema=False,
        )
        module_paths.update(_module_route_keys(module_prefix, registration.router))
        api_prefix = api_prefixes.get(registration.module)
        if api_prefix:
            owner = seen_prefixes.get(api_prefix)
            if owner is not None:
                raise ValueError(
                    f"api_prefix {api_prefix!r} is claimed by both {owner!r} and"
                    f" {registration.module!r}: each stable prefix needs one owner"
                    " (ticket #221 formalizes this check at build time)."
                )
            for route in app.routes:
                if (
                    isinstance(route, APIRoute)
                    and route.path
                    and (route.path == api_prefix or route.path.startswith(api_prefix + "/"))
                ):
                    raise ValueError(
                        f"api_prefix {api_prefix!r} of module {registration.module!r}"
                        f" collides with the kernel route {sorted(route.methods or ())}"
                        f" {route.path} (ticket #221 formalizes this check at build time)."
                    )
            seen_prefixes[api_prefix] = registration.module
            app.include_router(
                registration.router,
                prefix=api_prefix,
                tags=[registration.module, *registration.tags],
                dependencies=guards,
                include_in_schema=True,
            )
            module_paths.update(_module_route_keys(api_prefix, registration.router))
    app.state.module_routers = tuple(registrations)
    app.state.module_route_paths = frozenset(module_paths)


def module_openapi_paths(
    registrations: Collection[RouterRegistration], *, enabled: Collection[str]
) -> dict[str, Any]:
    """OpenAPI paths for the tenant's enabled modules, tagged by module name."""
    paths: dict[str, Any] = {}
    for registration in registrations:
        if registration.module not in enabled:
            continue
        router: APIRouter = registration.router
        for route in router.routes:
            if not isinstance(route, APIRoute):
                continue
            full_path = f"/api/v1/m/{registration.module}{registration.prefix}{route.path}"
            for method in sorted(route.methods or ()):
                if method.upper() not in _HTTP_METHODS:
                    continue
                operation: dict[str, Any] = {
                    "summary": route.summary or f"{registration.module} {route.path}",
                    "tags": [registration.module, *(route.tags or [])],
                    "responses": {"200": {"description": "Successful response"}},
                }
                if route.description:
                    operation["description"] = route.description
                if route.operation_id:
                    operation["operationId"] = route.operation_id
                if route.deprecated:
                    operation["deprecated"] = True
                paths.setdefault(full_path, {})[method.lower()] = operation
    return paths


def collect_module_entries(group: str = "erp.modules") -> dict[str, ModuleEntry]:
    """Entry-point modules paired with repo manifests (``ARCHITECTURE.md`` §9.3).

    Discovery is entry points (installed modules) plus the manifest —
    nothing else. An installed module without a repo manifest (a packaged
    third-party module, or the platform running from an image without a
    manifest copy) pairs with a minimal manifest carrying its entry-point
    name; the dependency resolver orders by what the instances declare.
    The platform never special-cases a business module here (§9.11).
    ``JUSTERP_DEV_MODULES`` (set by ``erp dev --modules/--without``) restricts
    collection to the selected session modules; it is never set in images.
    """
    instances = discover_modules(group)
    selected = os.environ.get("JUSTERP_DEV_MODULES", "")
    if selected.strip():
        wanted = {item.strip() for item in selected.split(",") if item.strip()}
        instances = {name: module for name, module in instances.items() if name in wanted}
    directory = _modules_dir()
    manifests = load_repo_manifests(directory) if directory is not None else {}
    entries: dict[str, ModuleEntry] = {}
    for name, module in instances.items():
        manifest = manifests.get(name)
        if manifest is None:
            manifest = ModuleManifest(name=name, version="0")
        entries[name] = ModuleEntry(manifest=manifest, module=module)
    return entries


async def build_module_router_registrations(
    entries: dict[str, ModuleEntry] | None = None,
) -> tuple[RouterRegistration, ...]:
    """Resolve, register and freeze modules; return routers in module order."""
    if entries is None:
        entries = collect_module_entries()
    result = await register_modules(entries)
    return result.routers


_cached_registrations: tuple[RouterRegistration, ...] | None = None


def get_module_router_registrations() -> tuple[RouterRegistration, ...]:
    """Process-wide registrations for ``create_app`` (sync; runs once).

    Warms at import time (no running loop) via :func:`asyncio.run`. When the
    cache is unexpectedly cold inside a running loop, registration runs on a
    helper thread so the loop is never blocked; module ``register`` methods
    must stay thread-safe, which holds for the registry-only work they do
    here. Tests that need custom routers pass them to ``create_app``
    instead of touching this cache.
    """
    global _cached_registrations
    if _cached_registrations is not None:
        return _cached_registrations
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        _cached_registrations = asyncio.run(build_module_router_registrations())
        return _cached_registrations
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        _cached_registrations = pool.submit(
            asyncio.run, build_module_router_registrations()
        ).result()
    return _cached_registrations


def _test_reset_cache() -> None:
    """Drop the process-wide registration cache (unit tests only)."""
    global _cached_registrations
    _cached_registrations = None


__all__ = [
    "ENABLED_MODULES_TTL_SECONDS",
    "build_module_router_registrations",
    "clear_module_enabled_cache",
    "collect_module_entries",
    "enabled_modules_cached",
    "get_module_router_registrations",
    "module_openapi_paths",
    "mount_module_routers",
    "require_module_enabled",
]
