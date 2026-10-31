"""Process-start registration: run ``Module.register`` in dependency order.

The loader builds one :class:`RegistrationContext` per module and calls
``register`` dependencies-first. Each module receives per-module facades
(:class:`BoundControllers`, :class:`BoundHooks`, :class:`BoundServices`,
:class:`BoundRouters`, :class:`BoundJobs`) that attribute every
registration to the calling module, so call sites stay clean
(``ctx.services.provide("sales.pricing", DefaultPricing)``) while the
registries keep the module information they need for ordering and
dependency checks (``ARCHITECTURE.md`` sections 9.4, 10.4, 10.7).

After every module registered, the loader freezes the controller, hook,
service and router registries with the resolved order and declared dependencies.
Hooks register directly on the shared :class:`HookRegistry` with the
calling module attached, so priority / module-dependency ordering and
freeze validation are the registry's job (``ARCHITECTURE.md`` section
10.3).

Per-tenant enablement (``meta.tenant_module``) is intentionally out of
scope here: it needs the database tables from issue #7. ``on_install`` /
``on_upgrade`` exist on the base class so modules can implement them, but
nothing calls them yet.
"""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import ClassVar, ParamSpec, Protocol, cast, runtime_checkable
from uuid import UUID

from fastapi import APIRouter

from erp_core.controllers import ControllerRegistry
from erp_core.events import EventHandlerRegistry, EventHandlerSpec
from erp_core.hooks import HookEvent, HookRegistry
from erp_core.jobs import JobRegistry, JobSpec, ScheduleRegistry, ScheduleSpec
from erp_core.modules.errors import ModuleDefinitionError, ModuleRegistrationError
from erp_core.modules.manifest import ModuleManifest
from erp_core.modules.resolver import ResolvedModules, resolve
from erp_core.modules.routers import RouterRegistration, RouterRegistry
from erp_core.services import ServiceRegistry

__all__ = [
    "BoundControllers",
    "BoundEventHandlers",
    "BoundHooks",
    "BoundJobs",
    "BoundRouters",
    "BoundSchedules",
    "BoundServices",
    "EventHandlerRegistration",
    "JobRegistration",
    "Module",
    "ModuleEntry",
    "RegistrationContext",
    "RegistrationResult",
    "RouterRegistration",
    "ScheduledRegistration",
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
class JobRegistration:
    """One collected background job: owning module, job name, function."""

    module: str
    name: str
    fn: Callable[..., object]


@dataclass(frozen=True, slots=True)
class ScheduledRegistration:
    """One collected schedule: owning module, schedule name, cron, function."""

    module: str
    name: str
    cron: str
    fn: Callable[..., object]


@dataclass(frozen=True, slots=True)
class EventHandlerRegistration:
    """One collected event handler: owning module, event type, function."""

    module: str
    event_type: str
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
    """Per-module view of the shared :class:`HookRegistry`."""

    def __init__(self, module: str, registry: HookRegistry) -> None:
        self._module = module
        self._registry = registry

    def register(
        self,
        entity: str,
        event: HookEvent,
        fn: Callable[P, Awaitable[None]],
        *,
        priority: int = 100,
    ) -> Callable[P, Awaitable[None]]:
        """Register ``fn`` as a hook for ``entity``/``event`` (usable as decorator)."""
        return self._registry.register(entity, event, fn, module=self._module, priority=priority)


class BoundRouters:
    """Per-module router collection (``ARCHITECTURE.md`` §9.4, §10.6)."""

    def __init__(self, module: str, registry: RouterRegistry) -> None:
        self._module = module
        self._registry = registry

    def add(self, router: APIRouter, *, prefix: str = "", tags: Sequence[str] = ()) -> None:
        """Collect ``router`` to be mounted under ``/api/v1/m/<module>`` + prefix."""
        self._registry.register(router, module=self._module, prefix=prefix, tags=tuple(tags))


class BoundSchedules:
    """Per-module schedule collection (mirrors ``BoundJobs``)."""

    def __init__(self, module: str, sink: list[ScheduledRegistration]) -> None:
        self._module = module
        self._sink = sink


class BoundEventHandlers:
    """Per-module event-handler collection (mirrors ``BoundJobs``)."""

    def __init__(self, module: str, sink: list[EventHandlerRegistration]) -> None:
        self._module = module
        self._sink = sink


class BoundJobs:
    """Per-module job collection: registers on the shared registries.

    ``add`` collects a bare function under an explicit name; ``load``
    discovers ``@job`` / ``@scheduled`` / ``@on_event`` functions from a
    module object (``ARCHITECTURE.md`` §9.4, ``jobs.py`` entry). Registries
    get the module attached for deterministic cross-module handler order.
    """

    def __init__(
        self,
        module: str,
        sink: list[JobRegistration],
        scheduled_sink: list[ScheduledRegistration],
        handlers_sink: list[EventHandlerRegistration],
        jobs: JobRegistry,
        schedules: ScheduleRegistry,
        handlers: EventHandlerRegistry,
    ) -> None:
        self._module = module
        self._sink = sink
        self._scheduled_sink = scheduled_sink
        self._handlers_sink = handlers_sink
        self._jobs = jobs
        self._schedules = schedules
        self._handlers = handlers

    def add(self, job: Callable[..., Awaitable[object]], *, name: str) -> None:
        """Collect ``job`` under ``name`` for this module, in registration order."""
        spec = JobSpec(name=name)
        self._jobs.register(spec, job, module=self._module)
        self._sink.append(JobRegistration(module=self._module, name=name, fn=job))

    def load(self, source: object) -> None:
        """Discover jobs, schedules and handlers from a module object.

        Every ``@job`` / ``@scheduled`` function lands on the shared job
        (and schedule) registry; every ``@on_event`` function on the shared
        handler registry. ``@scheduled`` functions appear in both the job
        and the schedule collections under the same name.
        """
        try:
            namespace = vars(source)
        except TypeError as exc:
            raise ModuleRegistrationError(
                f"Module '{self._module}': ctx.jobs.load() expects a module object, "
                f"got {type(source).__name__}."
            ) from exc
        for member in namespace.values():
            if not callable(member):
                continue
            job_spec = getattr(member, "__job_spec__", None)
            if isinstance(job_spec, JobSpec):
                fn = cast("Callable[..., Awaitable[object]]", member)
                self._jobs.register(job_spec, fn, module=self._module)
                self._sink.append(
                    JobRegistration(module=self._module, name=str(job_spec), fn=member)
                )
            schedule_spec = getattr(member, "__schedule_spec__", None)
            if isinstance(schedule_spec, ScheduleSpec):
                fn = cast("Callable[..., Awaitable[object]]", member)
                self._schedules.register(schedule_spec, fn, module=self._module)
                self._scheduled_sink.append(
                    ScheduledRegistration(
                        module=self._module,
                        name=str(schedule_spec),
                        cron=schedule_spec.cron,
                        fn=member,
                    )
                )
            handler_spec = getattr(member, "__event_handler_spec__", None)
            if isinstance(handler_spec, EventHandlerSpec):
                fn = cast("Callable[..., Awaitable[object]]", member)
                self._handlers.register(handler_spec, fn, module=self._module)
                self._handlers_sink.append(
                    EventHandlerRegistration(
                        module=self._module, event_type=str(handler_spec), fn=member
                    )
                )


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
    hooks: HookRegistry
    jobs_registry: JobRegistry = field(default_factory=JobRegistry)
    schedules: ScheduleRegistry = field(default_factory=ScheduleRegistry)
    event_handlers: EventHandlerRegistry = field(default_factory=EventHandlerRegistry)
    router_registry: RouterRegistry = field(default_factory=RouterRegistry)
    routers: tuple[RouterRegistration, ...] = ()
    jobs: tuple[JobRegistration, ...] = ()
    scheduled: tuple[ScheduledRegistration, ...] = ()
    handlers: tuple[EventHandlerRegistration, ...] = ()


async def register_modules(
    entries: Mapping[str, ModuleEntry],
    *,
    controllers: ControllerRegistry | None = None,
    services: ServiceRegistry | None = None,
    hook_registry: HookRegistry | None = None,
    job_registry: JobRegistry | None = None,
    schedule_registry: ScheduleRegistry | None = None,
    event_handler_registry: EventHandlerRegistry | None = None,
    router_registry: RouterRegistry | None = None,
) -> RegistrationResult:
    """Resolve, register in dependency order, and freeze every registry.

    :param entries: Installed modules by name (manifest + instance).
    :param controllers: Registry to compose into (a fresh one by default).
    :param services: Registry to provide into (a fresh one by default).
    :param hook_registry: Registry to register hooks on (a fresh one by
        default, kept on the result). Frozen with the resolved order and
        declared dependencies together with the other registries.
    :param job_registry: Registry to register jobs on (a fresh one by
        default, kept on the result).
    :param schedule_registry: Registry to register schedules on.
    :param event_handler_registry: Registry to register event handlers on.
    :param router_registry: Registry to collect routers on (a fresh one by
        default, kept on the result). Frozen with the resolved order; the
        ordered registrations are also returned as ``routers``.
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
    hooks = hook_registry if hook_registry is not None else HookRegistry()
    jobs = job_registry if job_registry is not None else JobRegistry()
    schedules = schedule_registry if schedule_registry is not None else ScheduleRegistry()
    handlers = (
        event_handler_registry if event_handler_registry is not None else EventHandlerRegistry()
    )
    routers = router_registry if router_registry is not None else RouterRegistry()
    for name in order:
        service_registry.register_module(name, resolved.dependencies[name])

    job_sink: list[JobRegistration] = []
    scheduled_sink: list[ScheduledRegistration] = []
    handlers_sink: list[EventHandlerRegistration] = []
    for name in order:
        ctx = RegistrationContext(
            module=name,
            controllers=BoundControllers(name, controller_registry),
            hooks=BoundHooks(name, hooks),
            services=BoundServices(name, service_registry),
            routers=BoundRouters(name, routers),
            jobs=BoundJobs(
                name,
                job_sink,
                scheduled_sink,
                handlers_sink,
                jobs,
                schedules,
                handlers,
            ),
        )
        try:
            outcome = entries[name].module.register(ctx)
            if inspect.isawaitable(outcome):
                await outcome
        except Exception as exc:
            raise ModuleRegistrationError(f"Module '{name}' failed to register: {exc}") from exc

    hooks.freeze(module_order=order, dependencies=dict(resolved.dependencies))
    controller_registry.freeze(module_order=order, dependencies=resolved.dependencies)
    service_registry.freeze()
    jobs.freeze()
    schedules.freeze()
    handlers.freeze(module_order=order, dependencies=dict(resolved.dependencies))
    routers.freeze(module_order=order, dependencies=dict(resolved.dependencies))
    return RegistrationResult(
        order=tuple(order),
        dependencies=dict(resolved.dependencies),
        manifests=dict(manifests),
        controllers=controller_registry,
        services=service_registry,
        hooks=hooks,
        jobs_registry=jobs,
        schedules=schedules,
        event_handlers=handlers,
        router_registry=routers,
        routers=routers.ordered(),
        jobs=tuple(job_sink),
        scheduled=tuple(scheduled_sink),
        handlers=tuple(handlers_sink),
    )
