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
scope here: it lives in :mod:`erp_core.modules.lifecycle`, which applies
``EnablePlan`` / ``DisablePlan`` and runs ``on_install`` / ``on_upgrade``
inside a tenant-scoped :class:`TenantContext`.
"""

from __future__ import annotations

import inspect
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, ClassVar, ParamSpec, Protocol, cast, runtime_checkable
from uuid import UUID

from fastapi import APIRouter

if TYPE_CHECKING:  # kind contract only; runtime import would cycle
    from erp_core.config_kinds.model import ConfigKind

from erp_core.controllers import (
    ControllerRegistry,
    ControllerRegistryError,
    global_controller_registrations,
)
from erp_core.db import EngineConnection
from erp_core.events import EventHandlerRegistry, EventHandlerSpec
from erp_core.finished_files import FileSource
from erp_core.hooks import (
    HookEvent,
    HookRegistry,
    HookRegistryError,
    global_hook_registrations,
)
from erp_core.jobs import JobRegistry, JobSpec, ScheduleRegistry, ScheduleSpec
from erp_core.modules.errors import ModuleDefinitionError, ModuleRegistrationError
from erp_core.modules.features import FeatureRegistry
from erp_core.modules.manifest import AvailableWhen, ModuleManifest
from erp_core.modules.resolver import ResolvedModules, resolve
from erp_core.modules.routers import RouterRegistration, RouterRegistry
from erp_core.services import ServiceRegistry

__all__ = [
    "BoundControllers",
    "BoundEventHandlers",
    "BoundFeatures",
    "BoundFiles",
    "BoundHooks",
    "BoundJobs",
    "BoundRouters",
    "BoundSchedules",
    "BoundServices",
    "EventHandlerRegistration",
    "JobRegistration",
    "KindRegistration",
    "Module",
    "ModuleEntry",
    "RegistrationContext",
    "RegistrationResult",
    "RouterRegistration",
    "ScheduledRegistration",
    "TenantContext",
    "check_global_decorator_orphans",
    "register_modules",
]

P = ParamSpec("P")

logger = logging.getLogger(__name__)

#: Global decorator registrations already reported (issue #192): each
#: orphan warns once per process, no matter how often the engine reboots.
_warned_orphan_keys: set[tuple[str, str]] = set()


@runtime_checkable
class TenantContext(Protocol):
    """Tenant scope for ``on_install`` / ``on_upgrade`` (``ARCHITECTURE.md`` §9.7).

    The activation service (:mod:`erp_core.modules.lifecycle`) builds a
    concrete value per tenant inside the enable/upgrade transaction: the
    transaction's connection (tenant-scoped like ``RequestContext``) plus
    the tenant id. Hooks must be idempotent and tenant-scoped: they only
    ever see their own ``tenant_id`` and must filter every write by it.
    """

    @property
    def tenant_id(self) -> UUID:
        """The tenant the hook runs for."""
        ...

    @property
    def connection(self) -> EngineConnection:
        """The enable/upgrade transaction's connection (tenant-scoped)."""
        ...


class Module:
    """In-process module: business logic plugged into the engine at startup.

    Subclass, set :attr:`name` to the manifest name, and override
    :meth:`register` to wire controllers, hooks, routers, jobs and services.
    ``register`` may be sync or async; the loader awaits it when needed.
    """

    name: ClassVar[str] = ""
    reinstall_on_enable: ClassVar[bool] = False
    #: Configuration kinds this module contributes (issue #224).
    #:
    #: Each entry plugs one module-owned object into configuration as
    #: code through the kernel interface
    #: (:mod:`erp_core.config_kinds`): the config engine exports, plans
    #: and applies it whenever the ``config_as_code`` module is in the
    #: build, and simply ignores it otherwise. Declare the relationship
    #: in the manifest too (``uses: [{feature: config.kinds, ...}]``)
    #: so the build degradation report names it.
    config_kinds: ClassVar[tuple[ConfigKind, ...]] = ()

    def register(self, ctx: RegistrationContext) -> Awaitable[None] | None:
        """Wire this module's extensions into ``ctx`` (dependency order).

        Called once at process start, after the module's dependencies
        registered. The default is a no-op for metadata-only modules.
        """
        return None

    async def on_install(self, tenant_ctx: TenantContext) -> None:
        """Seed fixtures and defaults when a tenant enables the module.

        Runs once per tenant on first enable, inside the same transaction
        that inserts the ``meta.tenant_module`` rows (``ARCHITECTURE.md``
        §9.7). Must be idempotent and tenant-scoped: filter every write
        by ``tenant_ctx.tenant_id``. Re-enabling a disabled module keeps
        its data and does not run again unless ``reinstall_on_enable`` is
        True.
        """
        return

    async def on_upgrade(self, tenant_ctx: TenantContext, from_version: str) -> None:
        """Migrate tenant data from ``from_version`` to the running version.

        Runs once per enabled tenant after a module version move, one
        transaction per tenant. Must be idempotent: a retried upgrade
        re-runs it safely.
        """
        return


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


@dataclass(frozen=True, slots=True)
class KindRegistration:
    """One contributed configuration kind: owning module and kind name (issue #224)."""

    module: str
    name: str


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


class BoundFeatures:
    """Per-module view of the shared :class:`FeatureRegistry` (§9.12)."""

    def __init__(self, module: str, registry: FeatureRegistry) -> None:
        self._module = module
        self._registry = registry

    def provide(
        self,
        feature: str,
        fn: Callable[..., object] | None = None,
        *,
        available_when: tuple[AvailableWhen, ...] = (),
        check: Callable[[str], bool | str | Awaitable[bool | str | None] | None] | None = None,
    ) -> None:
        """Offer ``feature`` from this module (``ARCHITECTURE.md`` §9.12).

        ``fn`` runs the capability when a caller uses ``ctx.features.call``
        (``None`` for availability-only flags such as view renderers);
        ``available_when`` adds declarative checks on top of the manifest's
        own; ``check`` is an optional Python probe receiving the tenant id.
        The probe returns ``False`` for unavailable, a ``str`` for
        unavailable with that reason (name the missing library and the
        fix), anything else for available.
        """
        self._registry.provide(
            feature, module=self._module, fn=fn, available_when=available_when, probe=check
        )


class BoundFiles:
    """Per-module view of the sources of the page "My files" (SDK 1.17.0)."""

    def __init__(self, module: str, sink: dict[str, FileSource]) -> None:
        self._module = module
        self._sink = sink

    def provide(self, source: FileSource) -> None:
        """Offer this module's finished files on the page; one source per module."""
        if self._module in self._sink:
            raise ModuleRegistrationError(f"Module '{self._module}' offers its files twice")
        self._sink[self._module] = source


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


def check_global_decorator_orphans(
    hooks: HookRegistry,
    controllers: ControllerRegistry,
    *,
    strict: bool = False,
) -> None:
    """Warn (or fail, when ``strict``) on global decorators missing from the engine (#192).

    Production modules reach the engine through ``ctx.hooks.register`` /
    ``ctx.controllers`` inside ``Module.register``; the global ``@hook`` /
    ``@controller`` / ``@extends`` decorators are for tests and examples
    only. Every decorated function or class that never reached the frozen
    engine ``hooks`` / ``controllers`` is logged once at WARNING with its
    qualified name and module, telling the author to register it from
    ``Module.register``. With ``strict=True`` the same orphans raise a
    startup error instead (``STRICT_GLOBAL_DECORATORS``).
    """
    reached_hooks = {id(fn) for fn in hooks.all_functions()}
    reached_controllers = {
        (entity, id(cls))
        for entity, cls in (*controllers.owner_entries(), *controllers.mixin_entries())
    }
    hook_orphans = [reg for reg in global_hook_registrations() if id(reg[2]) not in reached_hooks]
    owner_orphans, mixin_orphans = global_controller_registrations()
    controller_orphans = [
        (entity, cls, module, kind)
        for kind, regs in (("@controller", owner_orphans), ("@extends", mixin_orphans))
        for entity, cls, module in regs
        if (entity, id(cls)) not in reached_controllers
    ]
    if strict:
        if hook_orphans:
            detail = "; ".join(
                f"'{fn.__qualname__}' ({fn.__module__}) for '{entity}' event '{event}'"
                for entity, event, fn, _module in hook_orphans
            )
            raise HookRegistryError(
                f"Global @hook decorators never reached the engine registries: {detail}. "
                "Register them with ctx.hooks.register(...) inside Module.register(); "
                "the global @hook decorator is for tests and examples only."
            )
        if controller_orphans:
            detail = "; ".join(
                f"'{cls.__qualname__}' ({cls.__module__}) {kind} for '{entity}'"
                for entity, cls, _module, kind in controller_orphans
            )
            raise ControllerRegistryError(
                "Global @controller/@extends decorators never reached the engine "
                f"registries: {detail}. Register them with ctx.controllers "
                "(register_owner/register_mixin) inside Module.register(); the global "
                "decorators are for tests and examples only."
            )
        return
    for entity, event, fn, _module in hook_orphans:
        key = ("hook", str(id(fn)))
        if key in _warned_orphan_keys:
            continue
        _warned_orphan_keys.add(key)
        logger.warning(
            "Global @hook '%s' (%s) for '%s' event '%s' never reached the "
            "engine registries: register it with ctx.hooks.register(...) inside "
            "Module.register(); the global @hook decorator is for tests and "
            "examples only.",
            getattr(fn, "__qualname__", repr(fn)),
            getattr(fn, "__module__", "?"),
            entity,
            event,
        )
    for entity, cls, _module, kind in controller_orphans:
        key = ("controller", str(id(cls)))
        if key in _warned_orphan_keys:
            continue
        _warned_orphan_keys.add(key)
        logger.warning(
            "Global %s '%s' (%s) for entity '%s' never reached the engine "
            "registries: register it with ctx.controllers (register_owner/"
            "register_mixin) inside Module.register(); the global decorators are "
            "for tests and examples only.",
            kind,
            getattr(cls, "__qualname__", repr(cls)),
            getattr(cls, "__module__", "?"),
            entity,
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
    features: BoundFeatures
    files: BoundFiles


@dataclass(frozen=True, slots=True)
class RegistrationResult:
    """Everything wired at startup: order, registries, and collected items."""

    order: tuple[str, ...]
    dependencies: dict[str, tuple[str, ...]]
    manifests: dict[str, ModuleManifest]
    controllers: ControllerRegistry
    services: ServiceRegistry
    hooks: HookRegistry
    features: FeatureRegistry = field(default_factory=FeatureRegistry)
    jobs_registry: JobRegistry = field(default_factory=JobRegistry)
    schedules: ScheduleRegistry = field(default_factory=ScheduleRegistry)
    event_handlers: EventHandlerRegistry = field(default_factory=EventHandlerRegistry)
    router_registry: RouterRegistry = field(default_factory=RouterRegistry)
    routers: tuple[RouterRegistration, ...] = ()
    jobs: tuple[JobRegistration, ...] = ()
    scheduled: tuple[ScheduledRegistration, ...] = ()
    handlers: tuple[EventHandlerRegistration, ...] = ()
    kinds: tuple[KindRegistration, ...] = ()
    files: Mapping[str, FileSource] = field(default_factory=dict)


async def register_modules(
    entries: Mapping[str, ModuleEntry],
    *,
    controllers: ControllerRegistry | None = None,
    services: ServiceRegistry | None = None,
    hook_registry: HookRegistry | None = None,
    feature_registry: FeatureRegistry | None = None,
    job_registry: JobRegistry | None = None,
    schedule_registry: ScheduleRegistry | None = None,
    event_handler_registry: EventHandlerRegistry | None = None,
    router_registry: RouterRegistry | None = None,
    strict_global_decorators: bool = False,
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
    :param feature_registry: Registry to register features on (a fresh one
        by default, kept on the result). Manifest-declared
        ``provides.features`` are pre-registered before any ``register``
        runs, so a provider's ``ctx.features.provide`` call merges its
        callable into its own manifest entry.
    :param strict_global_decorators: Turn the global-decorator orphan
        warning into a startup error (``STRICT_GLOBAL_DECORATORS``, off by
        default).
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
    # Stable prefixes share one URL space: a duplicate or containment
    # overlap fails the load with both owners, before any code runs
    # (issue #221). The kernel's own routes are unknown at this layer, so
    # only module-module collisions and the reserved namespace apply here;
    # the kernel shadow rule is enforced at mount and at build time, where
    # the kernel routes are known.
    from erp_core.modules.api_prefixes import validate_api_prefixes

    validate_api_prefixes(manifests)

    controller_registry = controllers if controllers is not None else ControllerRegistry()
    service_registry = services if services is not None else ServiceRegistry()
    hooks = hook_registry if hook_registry is not None else HookRegistry()
    jobs = job_registry if job_registry is not None else JobRegistry()
    schedules = schedule_registry if schedule_registry is not None else ScheduleRegistry()
    handlers = (
        event_handler_registry if event_handler_registry is not None else EventHandlerRegistry()
    )
    routers = router_registry if router_registry is not None else RouterRegistry()
    features = feature_registry if feature_registry is not None else FeatureRegistry()
    # The kernel is not a module (§9.11): its features register first, on
    # every boot, even with no modules at all. Same-module re-provides
    # merge, so a second call (tests, reloads) never fails.
    from erp_core.kernel.features import register_kernel_features

    register_kernel_features(features)
    for name in order:
        service_registry.register_module(name, resolved.dependencies[name])
    # Manifest-declared features first, so ``Module.register`` merges its
    # callable and probe into its own manifest entry (§9.12). A feature two
    # manifests claim fails here with both module names, before any code runs.
    for name in order:
        manifest = manifests[name]
        for feature in manifest.provides_features:
            features.provide(feature, module=name, available_when=manifest.available_when)

    job_sink: list[JobRegistration] = []
    scheduled_sink: list[ScheduledRegistration] = []
    handlers_sink: list[EventHandlerRegistration] = []
    kinds_sink: list[KindRegistration] = []
    files_sink: dict[str, FileSource] = {}
    from erp_core.config_kinds.registry import register_config_kind

    for name in order:
        ctx = RegistrationContext(
            module=name,
            controllers=BoundControllers(name, controller_registry),
            hooks=BoundHooks(name, hooks),
            services=BoundServices(name, service_registry),
            features=BoundFeatures(name, features),
            files=BoundFiles(name, files_sink),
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
        # Configuration kinds the module contributes (issue #224): kernel
        # interface, module-owned objects. A taken name fails fast here,
        # before any request could plan against a half-wired registry.
        for kind in entries[name].module.config_kinds:
            register_config_kind(kind, module=name)
            kinds_sink.append(KindRegistration(module=name, name=kind.name))

    hooks.freeze(module_order=order, dependencies=dict(resolved.dependencies))
    controller_registry.freeze(module_order=order, dependencies=resolved.dependencies)
    service_registry.freeze()
    features.freeze()
    jobs.freeze()
    schedules.freeze()
    handlers.freeze(module_order=order, dependencies=dict(resolved.dependencies))
    routers.freeze(module_order=order, dependencies=dict(resolved.dependencies))
    check_global_decorator_orphans(hooks, controller_registry, strict=strict_global_decorators)
    return RegistrationResult(
        order=tuple(order),
        dependencies=dict(resolved.dependencies),
        manifests=dict(manifests),
        controllers=controller_registry,
        services=service_registry,
        hooks=hooks,
        features=features,
        jobs_registry=jobs,
        schedules=schedules,
        event_handlers=handlers,
        router_registry=routers,
        routers=routers.ordered(),
        jobs=tuple(job_sink),
        scheduled=tuple(scheduled_sink),
        handlers=tuple(handlers_sink),
        kinds=tuple(kinds_sink),
        files=files_sink,
    )
