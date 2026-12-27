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
from collections.abc import Collection, Iterator
from typing import Any
from uuid import UUID

from erp_core.deps import CurrentContext, TransactionContext
from erp_core.modules.discovery import discover_modules, load_repo_manifests
from erp_core.modules.manifest import ModuleManifest
from erp_core.modules.registration import ModuleEntry, RouterRegistration, register_modules
from fastapi import Depends, FastAPI, HTTPException
from fastapi.routing import APIRoute, APIRouter

from erp_api.idempotency import ANSWER_GONE_RESPONSE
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
    ``/api/v1/m/{module}`` only. Mounting honors the validated prefixes;
    the full collision checks live in
    :mod:`erp_core.modules.api_prefixes` (issue #221).
    """
    return {
        name: str(manifest.api_prefix)
        for name, manifest in _registered_manifests(None).items()
        if manifest.api_prefix is not None
    }


def _registered_manifests(
    registrations: Collection[RouterRegistration] | None,
) -> dict[str, ModuleManifest]:
    """Repo manifests for the registered modules (issue #221).

    ``None`` loads every repo manifest (for prefix lookup); a collection
    restricts to the registered modules. Empty when the checkout ships no
    manifests, so synthetic test registrations keep mounting under
    ``/api/v1/m/{module}``.
    """
    directory = _modules_dir()
    if directory is None:
        return {}
    try:
        manifests = load_repo_manifests(directory)
    except Exception:
        return {}
    if registrations is None:
        return dict(manifests)
    wanted = {registration.module for registration in registrations}
    return {name: manifest for name, manifest in manifests.items() if name in wanted}


def iter_served_routes(routes: Collection[Any]) -> Iterator[tuple[str, set[str]]]:
    """``(path, methods)`` for every served route, expanding deferred includes.

    Recent FastAPI keeps ``include_router`` results as lazy
    ``_IncludedRouter`` entries in ``app.routes`` until they are served, so
    a plain ``isinstance(route, APIRoute)`` walk only sees routes declared
    directly on the app. This duck-typed walk expands those entries (and
    nested mounts/routers) without importing FastAPI internals, so the
    kernel surface below is complete on any FastAPI version.
    """
    for route in routes:
        expander = getattr(route, "effective_candidates", None)
        if callable(expander):
            yield from iter_served_routes(expander())
            continue
        nested = getattr(route, "routes", None)
        if isinstance(nested, list):
            yield from iter_served_routes(nested)
            continue
        path = getattr(route, "path", None)
        if isinstance(path, str) and path:
            methods = getattr(route, "methods", None) or ()
            yield path, {str(method).upper() for method in methods}


def kernel_route_paths(app: FastAPI) -> frozenset[str]:
    """Kernel route paths of a built app (issue #221).

    Every served route path minus the module-attributed mounts recorded by
    :func:`mount_module_routers` — the kernel surface the ``api_prefix``
    shadow rule (``ARCHITECTURE.md`` §9.11) validates against.
    """
    module_paths: Collection[str] = getattr(app.state, "module_route_paths", frozenset())
    served = {path for path, _methods in iter_served_routes(app.routes)}
    # ``module_route_paths`` holds ``"METHOD path"`` keys; only the path
    # half applies here.
    mounted = {key.split(" ", 1)[1] for key in module_paths if " " in key}
    return frozenset(served - mounted)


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
    mount there (in schema, same guards). Declared prefixes are validated
    up front against the kernel routes and each other — a collision names
    both owners and fails the boot (issue #221, ``ARCHITECTURE.md`` §9.11).

    Every mounted module route is recorded on ``app.state.module_route_paths``
    (``"METHOD path"`` strings, both mounts), so the isolation coverage
    gate in ``apps/api/tests/test_isolation.py`` can attribute module
    routes to their owning module instead of the kernel.
    """
    from erp_core.modules.api_prefixes import validate_api_prefixes

    # Snapshot the kernel routes first: later loop iterations append module
    # mounts to ``app.routes``, which must not validate against each other.
    kernel_paths = {path for path, _methods in iter_served_routes(app.routes)}
    validate_api_prefixes(_registered_manifests(registrations), kernel_paths)
    api_prefixes = _manifest_api_prefixes()
    module_paths: set[str] = set()
    for registration in registrations:
        guards = [
            Depends(require_rate_limit),
            Depends(require_module_enabled(registration.module)),
        ]
        for route in registration.router.routes:
            if isinstance(route, APIRoute) and hasattr(route.endpoint, "records"):  # @repeat_safe
                route.responses.setdefault(410, ANSWER_GONE_RESPONSE)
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


_kernel_paths_cache: frozenset[str] | None = None


def kernel_app_route_paths() -> frozenset[str]:
    """Kernel route paths from a module-free app build (cached; issue #221).

    The runtime enable/install paths validate a module's ``api_prefix``
    against these before changing anything, refusing collisions with 409.
    Building the app needs no database (pooling happens on serve), and
    registrations are cached process-wide, so repeated enables stay cheap.
    Tests needing isolation pass explicit paths instead of touching this.
    """
    global _kernel_paths_cache
    if _kernel_paths_cache is None:
        from erp_api.main import create_app

        app = create_app(module_routers=[])
        _kernel_paths_cache = kernel_route_paths(app)
    return _kernel_paths_cache


def _test_reset_cache() -> None:
    """Drop the process-wide registration cache (unit tests only)."""
    global _cached_registrations, _kernel_paths_cache
    _cached_registrations = None
    _kernel_paths_cache = None


__all__ = [
    "ENABLED_MODULES_TTL_SECONDS",
    "build_module_router_registrations",
    "clear_module_enabled_cache",
    "collect_module_entries",
    "enabled_modules_cached",
    "get_module_router_registrations",
    "kernel_app_route_paths",
    "kernel_route_paths",
    "module_openapi_paths",
    "mount_module_routers",
    "require_module_enabled",
]
