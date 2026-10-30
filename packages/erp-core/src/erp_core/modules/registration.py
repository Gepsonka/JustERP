"""Process-start registration: run ``Module.register`` in dependency order.

The loader builds one :class:`RegistrationContext` per module and calls
``register`` dependencies-first. Each module receives per-module facades
(:class:`BoundControllers`, :class:`BoundHooks`, :class:`BoundServices`,
:class:`BoundRouters`, :class:`BoundJobs`) that attribute every
registration to the calling module, so call sites stay clean
(``ctx.services.provide("sales.pricing", DefaultPricing)``) while the
registries keep the module information they need for ordering and
dependency checks (``ARCHITECTURE.md`` sections 9.4, 10.4, 10.7).

After every module registered, the loader freezes the controller and
service registries with the resolved order and combined dependencies, and
forwards collected hooks to the hook registry when one is supplied:

- a registry with a ``register(entity, event, fn, *, module, priority)``
  method (the ``HookRegistry`` interface from ``ARCHITECTURE.md`` section
  10.3) receives each hook with its module and is frozen in the same order;
- otherwise the hooks are forwarded to the legacy ``erp_core.hooks``
  decorator registry, which orders by priority only;
- when no hook registry is supplied (the default), hooks are only
  collected on the result, ordered by priority, module order and
  registration sequence.

Per-tenant enablement (``meta.tenant_module``) is intentionally out of
scope here: it needs the database tables from issue #7. ``on_install`` /
``on_upgrade`` exist on the base class so modules can implement them, but
nothing calls them yet.
"""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import ClassVar, ParamSpec, Protocol, cast, runtime_checkable
from uuid import UUID

from fastapi import APIRouter

from erp_core import hooks as legacy_hooks
from erp_core.controllers import ControllerRegistry
from erp_core.modules.errors import ModuleDefinitionError, ModuleRegistrationError
from erp_core.modules.manifest import ModuleManifest
from erp_core.modules.resolver import ResolvedModules, resolve
from erp_core.services import ServiceRegistry

__all__ = [
    "BoundControllers",
    "BoundHooks",
    "BoundJobs",
    "BoundRouters",
    "BoundServices",
    "HookRegistration",
    "JobRegistration",
    "Module",
    "ModuleEntry",
    "RegistrationContext",
    "RegistrationResult",
    "RouterRegistration",
    "TenantContext",
    "register_modules",
]

P = ParamSpec("P")


@runtime_checkable
class TenantContext(Protocol):
    """Minimal tenant scope for ``on_install`` / ``on_upgrade``.

    Placeholder until issue #7 adds the tenant tables; the full context
    will satisfy this protocol (tenant-first, like ``RequestContext``).
    """

    tenant_id: UUID


class Module:
    """In-process module: business logic plugged into the engine at startup.

    Subclass, set :attr:`name` to the manifest name, and override
    :meth:`register` to wire controllers, hooks, routers, jobs and services.
    ``register`` may be sync or async; the loader awaits it when needed.
    """

    name: ClassVar[str] = ""

    def register(self, ctx: RegistrationContext) -> Awaitable[None] | None:
        """Wire this module's extensions into ``ctx`` (dependency order).

        Called once at process start, after the module's dependencies
        registered. The default is a no-op for metadata-only modules.
        """
        return None

    async def on_install(self, tenant_ctx: TenantContext) -> None:
        """Seed fixtures and defaults when a tenant enables the module."""
        return None

    async def on_upgrade(self, tenant_ctx: TenantContext, from_version: str) -> None:
        """Migrate tenant data from ``from_version`` to the running version."""
        return None


@dataclass(frozen=True, slots=True)
class ModuleEntry:
    """One installed module: its validated manifest plus its ``Module`` instance."""

    manifest: ModuleManifest
    module: Module


@dataclass(frozen=True, slots=True)
class HookRegistration:
    """One collected hook, attributed to its module for ordering."""

    module: str
    entity: str
    event: str
    fn: Callable[..., Awaitable[None]]
    priority: int = 100


@dataclass(frozen=True, slots=True)
class RouterRegistration:
    """One module router to mount (mounting itself happens in the API app)."""

    module: str
    router: APIRouter
    prefix: str = ""
    tags: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class JobRegistration:
    """One collected background job (collection only until the job system lands)."""

    module: str
    name: str
    fn: Callable[..., object]


class BoundControllers:
    """Per-module view of the shared :class:`ControllerRegistry`."""

    def __init__(self, module: str, registry: ControllerRegistry) -> None:
        self._module = module
        self._registry = registry

    def register_owner(self, entity: str, cls: type[object]) -> None:
        """Record the owning controller of ``entity`` for this module."""
        self._registry.register_owner(entity, cls, module=self._module)

    def register_mixin(self, entity: str, cls: type[object]) -> None:
        """Record a controller mixin extending ``entity`` for this module."""
        self._registry.register_mixin(entity, cls, module=self._module)


class BoundServices:
    """Per-module view of the shared :class:`ServiceRegistry`."""

    def __init__(self, module: str, registry: ServiceRegistry) -> None:
        self._module = module
        self._registry = registry

    def provide(self, name: str, impl: object, *, protocol: type[object] | None = None) -> None:
        """Expose a service implementation under ``name`` for this module."""
        self._registry.provide(name, impl, module=self._module, protocol=protocol)

    def override(self, name: str, impl: object) -> None:
        """Replace another module's service with ``impl`` for this module."""
        self._registry.override(name, impl, module=self._module)


class BoundHooks:
    """Per-module hook collection; forwarded to the hook registry at freeze."""

    def __init__(self, module: str, sink: list[HookRegistration]) -> None:
        self._module = module
        self._sink = sink

    def register(
        self,
        entity: str,
        event: str,
        fn: Callable[P, Awaitable[None]],
        *,
        priority: int = 100,
    ) -> Callable[P, Awaitable[None]]:
        """Collect ``fn`` as a hook for ``entity``/``event`` (usable as decorator)."""
        self._sink.append(
            HookRegistration(
                module=self._module,
                entity=entity,
                event=event,
                fn=fn,
                priority=priority,
            )
        )
        return fn

    def load(self, source: object) -> None:
        """Collect hooks from a module object whose functions use ``@hook``.

        ``erp_core.hooks.hook`` stamps each decorated function with its
        ``(entity, event, priority)`` spec; ``load`` picks those up and
        attributes them to this module. Prefer this over importing hook
        modules for side effects when a hook registry is forwarded at
        freeze: importing registers into the legacy global registry too,
        which would fire the hook twice.
        """
        try:
            namespace = vars(source)
        except TypeError as exc:
            raise ModuleRegistrationError(
                f"Module '{self._module}': ctx.hooks.load() expects a module object "
                f"with @hook-decorated functions, got {type(source).__name__}."
            ) from exc
        for member in namespace.values():
            spec = getattr(member, "__hook_spec__", None)
            if spec is None or not callable(member):
                continue
            try:
                entity, event, priority = spec
            except (TypeError, ValueError) as exc:
                raise ModuleRegistrationError(
                    f"Module '{self._module}': invalid hook spec {spec!r} on "
                    f"{getattr(member, '__name__', member)!r}."
                ) from exc
            if not isinstance(entity, str) or not isinstance(event, str):
                raise ModuleRegistrationError(
                    f"Module '{self._module}': invalid hook spec {spec!r} on "
                    f"{getattr(member, '__name__', member)!r} "
                    "(entity and event must be strings)."
                )
            if not isinstance(priority, int):
                raise ModuleRegistrationError(
                    f"Module '{self._module}': invalid hook spec {spec!r} on "
                    f"{getattr(member, '__name__', member)!r} (priority must be an int)."
                )
            self._sink.append(
                HookRegistration(
                    module=self._module,
                    entity=entity,
                    event=event,
                    fn=cast("Callable[..., Awaitable[None]]", member),
                    priority=priority,
                )
            )


class BoundRouters:
    """Per-module router collection."""

    def __init__(self, module: str, sink: list[RouterRegistration]) -> None:
        self._module = module
        self._sink = sink

    def add(self, router: APIRouter, *, prefix: str = "", tags: Sequence[str] = ()) -> None:
        """Collect ``router`` to be mounted under ``/api/v1/m/<module>`` + prefix."""
        self._sink.append(
            RouterRegistration(module=self._module, router=router, prefix=prefix, tags=tuple(tags))
        )


class BoundJobs:
    """Per-module job collection (no job registry exists yet; stored for later)."""

    def __init__(self, module: str, sink: list[JobRegistration]) -> None:
        self._module = module
        self._sink = sink

    def add(self, job: Callable[..., object], *, name: str) -> None:
        """Collect ``job`` under ``name`` for this module, in registration order."""
        self._sink.append(JobRegistration(module=self._module, name=name, fn=job))

    def load(self, source: object) -> None:
        """Collect jobs from a module object (reserved for the future job system).

        No ``@job`` decorator stamps ``__job_spec__`` yet, so this currently
        finds nothing; it exists so ``ctx.jobs.load(jobs)`` in ``register``
        keeps working when the decorator lands.
        """
        try:
            namespace = vars(source)
        except TypeError as exc:
            raise ModuleRegistrationError(
                f"Module '{self._module}': ctx.jobs.load() expects a module object, "
                f"got {type(source).__name__}."
            ) from exc
        for member in namespace.values():
            spec = getattr(member, "__job_spec__", None)
            if spec is None or not callable(member):
                continue
            self._sink.append(JobRegistration(module=self._module, name=str(spec), fn=member))


@dataclass(frozen=True, slots=True)
class RegistrationContext:
    """Per-module registration view (``ARCHITECTURE.md`` section 9.4).

    The loader builds one per module with the shared registries underneath;
    every facade attributes registrations to :attr:`module` automatically.
    """

    module: str
    controllers: BoundControllers
    hooks: BoundHooks
    services: BoundServices
    routers: BoundRouters
    jobs: BoundJobs


@dataclass(frozen=True, slots=True)
class RegistrationResult:
    """Everything wired at startup: order, registries, and collected items."""

    order: tuple[str, ...]
    dependencies: dict[str, tuple[str, ...]]
    manifests: dict[str, ModuleManifest]
    controllers: ControllerRegistry
    services: ServiceRegistry
    routers: tuple[RouterRegistration, ...] = ()
    jobs: tuple[JobRegistration, ...] = ()
    hooks: tuple[HookRegistration, ...] = ()


async def register_modules(
    entries: Mapping[str, ModuleEntry],
    *,
    controllers: ControllerRegistry | None = None,
    services: ServiceRegistry | None = None,
    hook_registry: object | None = None,
) -> RegistrationResult:
    """Resolve, register in dependency order, and freeze every registry.

    :param entries: Installed modules by name (manifest + instance).
    :param controllers: Registry to compose into (a fresh one by default).
    :param services: Registry to provide into (a fresh one by default).
    :param hook_registry: Hook registry to forward collected hooks to; when
        it exposes ``register(..., *, module, priority)`` and ``freeze`` the
        section-10.3 interface is used, otherwise the legacy global registry.
        ``None`` (default) only collects hooks on the result.
    :raises ModuleDefinitionError: A ``Module.name`` or manifest name does
        not match its entry key.
    :raises ModuleRegistrationError: A ``register`` method failed.
    """
    manifests = {name: entry.manifest for name, entry in entries.items()}
    for name, entry in entries.items():
        if not entry.module.name or entry.module.name != name:
            raise ModuleDefinitionError(
                f"Entry '{name}' holds a Module named {entry.module.name!r}: "
                "Module.name must match the manifest and entry-point name."
            )
        if entry.manifest.name != name:
            raise ModuleDefinitionError(
                f"Entry '{name}' holds manifest '{entry.manifest.name}': "
                "manifest names must match the module directory and entry-point name."
            )
    resolved: ResolvedModules = resolve(manifests)
    order = list(resolved.order)

    controller_registry = controllers if controllers is not None else ControllerRegistry()
    service_registry = services if services is not None else ServiceRegistry()
    for name in order:
        service_registry.register_module(name, resolved.dependencies[name])

    hook_sink: list[HookRegistration] = []
    router_sink: list[RouterRegistration] = []
    job_sink: list[JobRegistration] = []
    for name in order:
        ctx = RegistrationContext(
            module=name,
            controllers=BoundControllers(name, controller_registry),
            hooks=BoundHooks(name, hook_sink),
            services=BoundServices(name, service_registry),
            routers=BoundRouters(name, router_sink),
            jobs=BoundJobs(name, job_sink),
        )
        try:
            outcome = entries[name].module.register(ctx)
            if inspect.isawaitable(outcome):
                await outcome
        except Exception as exc:
            raise ModuleRegistrationError(f"Module '{name}' failed to register: {exc}") from exc

    ordered_hooks = _order_hooks(hook_sink, order)
    _forward_hooks(ordered_hooks, hook_registry, resolved)
    controller_registry.freeze(module_order=order, dependencies=resolved.dependencies)
    service_registry.freeze()
    return RegistrationResult(
        order=tuple(order),
        dependencies=dict(resolved.dependencies),
        manifests=dict(manifests),
        controllers=controller_registry,
        services=service_registry,
        routers=tuple(router_sink),
        jobs=tuple(job_sink),
        hooks=tuple(ordered_hooks),
    )


def _order_hooks(sink: Sequence[HookRegistration], order: Sequence[str]) -> list[HookRegistration]:
    """Priority first, then module dependency order, then registration sequence."""
    position = {name: index for index, name in enumerate(order)}
    indexed = sorted(
        enumerate(sink),
        key=lambda pair: (pair[1].priority, position.get(pair[1].module, 0), pair[0]),
    )
    return [item for _, item in indexed]


def _forward_hooks(
    ordered_hooks: Sequence[HookRegistration],
    hook_registry: object | None,
    resolved: ResolvedModules,
) -> None:
    """Forward collected hooks to the hook registry, if one was supplied."""
    if hook_registry is None:
        return
    register = getattr(hook_registry, "register", None)
    if callable(register):
        for item in ordered_hooks:
            register(item.entity, item.event, item.fn, module=item.module, priority=item.priority)
    else:
        for item in ordered_hooks:
            legacy_hooks.hook(item.entity, item.event, item.priority)(item.fn)
    freeze = getattr(hook_registry, "freeze", None)
    if callable(freeze):
        freeze(module_order=list(resolved.order), dependencies=dict(resolved.dependencies))
