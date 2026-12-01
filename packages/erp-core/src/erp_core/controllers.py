"""Controller + mixin registries (extend, never fork).

Each entity has exactly one owner controller; other modules change its
behavior with ``@extends`` mixins instead of editing the owner's source.
At startup the registry composes one concrete controller per entity by
stacking mixins in module dependency order: the last-loaded mixin (from
the most dependent module) comes first in the MRO, so it wraps everything
below it and ``super()`` chains run from the most dependent module down
to the owner (see ``ARCHITECTURE.md`` section 10.4).

Typical startup wiring (the module loader does not exist yet, so the
dependency order and declared dependencies are explicit inputs)::

    registry = ControllerRegistry()
    registry.register_owner("sales.SalesOrder", SalesOrder, module="sales")
    registry.register_mixin("sales.SalesOrder", SalesOrderDiscount, module="discounts")
    controllers = registry.freeze(
        module_order=["sales", "discounts"],
        dependencies={"discounts": ["sales"]},
    )

Composition problems are startup errors raised at build time: two owners
for one entity, a mixin with no owner, a mixin whose module does not
depend on the owner's module, or a mixin that cannot be ordered. A mixin
method that looks like a typo of an owner method only warns.
"""

from __future__ import annotations

import difflib
import warnings
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, TypeVar

if TYPE_CHECKING:
    from erp_core.modules.features import FeaturesView
    from erp_core.services import ServiceRegistry

T = TypeVar("T", bound=type[Any])
F = TypeVar("F", bound=Callable[..., Any])

__all__ = [
    "Controller",
    "ControllerDependencyError",
    "ControllerMixinWarning",
    "ControllerRegistry",
    "ControllerRegistryError",
    "DuplicateOwnerError",
    "MissingOwnerError",
    "build_controller",
    "computed",
    "controller",
    "extends",
    "freeze_controllers",
    "global_controller_registrations",
]


class Controller:
    """Base class for entity controllers (owning module).

    The owner holds the document and defines the leaf implementations of
    the business logic. ``validate`` and ``on_submit`` are no-ops here so
    that ``super()`` chains started by owners and mixins terminate.

    ``features`` / ``services`` are bound by the request pipeline
    (``ARCHITECTURE.md`` §9.12): ``await self.features.available("id")``
    gates optional behavior and ``self.services.optional(name)`` returns
    ``None`` for an absent provider. Both stay ``None`` (unbound) outside
    a request — for example in unit tests that instantiate controllers
    directly — so controllers must treat them as optional.
    """

    features: FeaturesView | None
    services: ServiceRegistry | None

    def __init__(self, doc: Any) -> None:
        self.doc = doc
        self.features = None
        self.services = None

    async def validate(self) -> None:
        """Check the document before writing. Owners and mixins chain via ``super()``."""
        return

    async def on_submit(self) -> None:
        """React to document submission. Owners and mixins chain via ``super()``."""
        return


class ControllerRegistryError(Exception):
    """Base error for controller composition failures (raised at build time)."""


class DuplicateOwnerError(ControllerRegistryError):
    """Two ``@controller`` owners were registered for one entity."""


class MissingOwnerError(ControllerRegistryError):
    """A mixin (or lookup) names an entity that has no ``@controller`` owner."""


class ControllerDependencyError(ControllerRegistryError):
    """A mixin comes from a module that does not depend on the owner's module."""


class ControllerMixinWarning(UserWarning):
    """A mixin defines a method the owner does not have that looks like a typo.

    Warn-only: extra methods on mixins are allowed, so this never raises.
    """


@dataclass(frozen=True, slots=True)
class _OwnerRegistration:
    entity: str
    cls: type[Any]
    module: str


@dataclass(frozen=True, slots=True)
class _MixinRegistration:
    entity: str
    cls: type[Any]
    module: str | None


def _owner_module_from_entity(entity: str) -> str:
    module, sep, _ = entity.partition(".")
    if not sep or not module:
        raise ControllerRegistryError(
            f"Invalid entity key {entity!r}: expected '<module>.<Entity>' "
            "(e.g. 'sales.SalesOrder') so the owning module can be recorded."
        )
    return module


def _check_module_order(module_order: Sequence[str]) -> None:
    seen: set[str] = set()
    duplicates: set[str] = set()
    for module in module_order:
        if module in seen:
            duplicates.add(module)
        seen.add(module)
    if duplicates:
        raise ControllerRegistryError(
            f"module_order contains duplicates: {sorted(duplicates)}. "
            "Pass each module name once, dependencies first."
        )


def _transitive_dependencies(module: str, dependencies: Mapping[str, Sequence[str]]) -> set[str]:
    """All modules ``module`` depends on, directly or transitively."""
    seen: set[str] = set()
    stack = list(dependencies.get(module, ()))
    while stack:
        dependency = stack.pop()
        if dependency in seen:
            continue
        seen.add(dependency)
        stack.extend(dependencies.get(dependency, ()))
    return seen


def _composed_name(entity: str) -> str:
    return "".join(part[:1].upper() + part[1:] for part in entity.split(".")) + "Controller"


class ControllerRegistry:
    """Explicit registry of controller owners and mixins for one process.

    Registries are independent: create a fresh ``ControllerRegistry()`` in
    tests instead of sharing global state. The module-level ``@controller``
    / ``@extends`` decorators register into a default registry used by
    :func:`build_controller` and :func:`freeze_controllers`.
    """

    def __init__(self) -> None:
        self._owners: dict[str, list[_OwnerRegistration]] = {}
        self._mixins: dict[str, list[_MixinRegistration]] = {}
        self._built: dict[str, type[Any]] = {}
        self._frozen = False

    @property
    def entities(self) -> list[str]:
        """Entity keys with an owner or at least one mixin, sorted."""
        return sorted(set(self._owners) | set(self._mixins))

    def register_owner(self, entity: str, cls: type[Any], *, module: str | None = None) -> None:
        """Record the single owning controller class for ``entity``.

        ``module`` defaults to the entity key prefix (``sales`` in
        ``sales.SalesOrder``). Registering a second owner does not raise
        yet; :meth:`build`/:meth:`freeze` report duplicates as startup errors.
        """
        self._ensure_mutable()
        owner_module = module if module is not None else _owner_module_from_entity(entity)
        self._owners.setdefault(entity, []).append(_OwnerRegistration(entity, cls, owner_module))

    def register_mixin(self, entity: str, cls: type[Any], *, module: str | None = None) -> None:
        """Record a mixin class extending ``entity`` from module ``module``.

        ``module`` has no default: the registry needs it to order mixins by
        module dependency and to check the dependency is declared.
        """
        self._ensure_mutable()
        self._mixins.setdefault(entity, []).append(_MixinRegistration(entity, cls, module))

    def build(
        self,
        entity: str,
        *,
        module_order: Sequence[str],
        dependencies: Mapping[str, Sequence[str]] | None = None,
    ) -> type[Any]:
        """Compose the concrete controller for one ``entity``.

        ``module_order`` lists module names in dependency order
        (dependencies first); mixins from later modules wrap earlier ones.
        ``dependencies`` maps each module to its declared dependencies and
        enables the dependency check; ``None`` skips it.
        """
        order = list(module_order)
        _check_module_order(order)
        return self._build_one(entity, order, dependencies)

    def freeze(
        self,
        *,
        module_order: Sequence[str],
        dependencies: Mapping[str, Sequence[str]] | None = None,
    ) -> dict[str, type[Any]]:
        """Compose every registered controller and lock the registry.

        Returns a mapping of entity key to composed controller class.
        After ``freeze`` no more owners or mixins can be registered;
        use :meth:`get` to look controllers up afterwards.
        """
        order = list(module_order)
        _check_module_order(order)
        for entity in self.entities:
            self._built[entity] = self._build_one(entity, order, dependencies)
        self._frozen = True
        return dict(self._built)

    def get(self, entity: str) -> type[Any] | None:
        """Return the controller composed by the last :meth:`freeze`, if any."""
        return self._built.get(entity)

    def owner_entries(self) -> list[tuple[str, type[Any]]]:
        """Every registered ``(entity, owner class)`` pair (orphan check)."""
        return [(entity, item.cls) for entity, items in self._owners.items() for item in items]

    def mixin_entries(self) -> list[tuple[str, type[Any]]]:
        """Every registered ``(entity, mixin class)`` pair (orphan check)."""
        return [(entity, item.cls) for entity, items in self._mixins.items() for item in items]

    def _ensure_mutable(self) -> None:
        if self._frozen:
            raise ControllerRegistryError(
                "ControllerRegistry is frozen: register owners and mixins before freeze()."
            )

    def _build_one(
        self,
        entity: str,
        module_order: list[str],
        dependencies: Mapping[str, Sequence[str]] | None,
    ) -> type[Any]:
        owners = self._owners.get(entity, [])
        if len(owners) > 1:
            first, second = owners[0], owners[1]
            raise DuplicateOwnerError(
                f"Duplicate controller owner for entity '{entity}': "
                f"'{first.cls.__name__}' (module '{first.module}') and "
                f"'{second.cls.__name__}' (module '{second.module}') both claim ownership. "
                "Each entity must have exactly one @controller owner; "
                "other modules must extend it with @extends."
            )
        if not owners:
            names = [m.cls.__name__ for m in self._mixins.get(entity, [])]
            detail = f" Mixins registered without an owner: {names}." if names else ""
            raise MissingOwnerError(
                f"Cannot build controller for entity '{entity}': "
                f"no @controller owner is registered.{detail}"
            )
        owner = owners[0]
        ordered = self._order_mixins(entity, self._mixins.get(entity, []), module_order)
        if dependencies is not None:
            self._check_dependencies(entity, owner, ordered, dependencies)
        self._warn_typos(entity, owner, ordered)
        # Last-loaded mixin first in the MRO, so it wraps everything below it.
        bases = (*[m.cls for m in reversed(ordered)], owner.cls)
        return type(_composed_name(entity), bases, {})

    def _order_mixins(
        self,
        entity: str,
        mixins: list[_MixinRegistration],
        module_order: list[str],
    ) -> list[_MixinRegistration]:
        position = {module: index for index, module in enumerate(module_order)}
        ranked: list[tuple[int, int, _MixinRegistration]] = []
        for sequence, mixin in enumerate(mixins):
            if mixin.module is None:
                raise ControllerRegistryError(
                    f"Cannot order mixin '{mixin.cls.__name__}' for entity '{entity}': "
                    "no module recorded. Pass module='<name>' to @extends "
                    "or register_mixin() so the registry can order it by dependency."
                )
            if mixin.module not in position:
                raise ControllerRegistryError(
                    f"Cannot order mixin '{mixin.cls.__name__}' for entity '{entity}': "
                    f"module '{mixin.module}' is not in module_order {module_order}. "
                    "Pass the full module dependency order to build()/freeze()."
                )
            ranked.append((position[mixin.module], sequence, mixin))
        ranked.sort(key=lambda item: (item[0], item[1]))
        return [mixin for _, _, mixin in ranked]

    def _check_dependencies(
        self,
        entity: str,
        owner: _OwnerRegistration,
        mixins: list[_MixinRegistration],
        dependencies: Mapping[str, Sequence[str]],
    ) -> None:
        for mixin in mixins:
            if mixin.module is None or mixin.module == owner.module:
                continue
            declared = _transitive_dependencies(mixin.module, dependencies)
            if owner.module not in declared:
                raise ControllerDependencyError(
                    f"Mixin '{mixin.cls.__name__}' (module '{mixin.module}') extends "
                    f"entity '{entity}' owned by module '{owner.module}', but "
                    f"'{mixin.module}' does not declare a dependency on "
                    f"'{owner.module}'. Add '{owner.module}' to the 'depends' list "
                    f"in modules/{mixin.module}/module.yaml "
                    f"(declared dependencies of '{mixin.module}': {sorted(declared) or 'none'})."
                )

    def _warn_typos(
        self,
        entity: str,
        owner: _OwnerRegistration,
        mixins: list[_MixinRegistration],
    ) -> None:
        candidates = sorted(
            name
            for name in dir(owner.cls)
            if not name.startswith("_") and callable(getattr(owner.cls, name, None))
        )
        for mixin in mixins:
            for name in vars(mixin.cls):
                if name.startswith("_"):
                    continue
                if not callable(getattr(mixin.cls, name, None)):
                    continue
                if hasattr(owner.cls, name):
                    continue
                suggestions = difflib.get_close_matches(name, candidates, n=3, cutoff=0.75)
                if suggestions:
                    wanted = ", ".join(f"'{s}'" for s in suggestions)
                    warnings.warn(
                        f"Mixin '{mixin.cls.__name__}' (module '{mixin.module}') "
                        f"defines method '{name}' which does not exist on the owner "
                        f"of entity '{entity}' ('{owner.cls.__name__}'). "
                        f"Did you mean {wanted}?",
                        ControllerMixinWarning,
                        stacklevel=4,
                    )


_default_registry = ControllerRegistry()


def controller(entity: str, *, module: str | None = None) -> Callable[[T], T]:
    """Mark ``cls`` as the owning controller of ``entity`` (registers globally)."""

    def deco(cls: T) -> T:
        _default_registry.register_owner(entity, cls, module=module)
        return cls

    return deco


def extends(entity: str, *, module: str | None = None) -> Callable[[T], T]:
    """Mark ``cls`` as a mixin extending ``entity`` (registers globally)."""

    def deco(cls: T) -> T:
        _default_registry.register_mixin(entity, cls, module=module)
        return cls

    return deco


def build_controller(
    entity: str,
    *,
    module_order: Sequence[str],
    dependencies: Mapping[str, Sequence[str]] | None = None,
) -> type[Any]:
    """Compose the globally registered controller for one ``entity``."""
    return _default_registry.build(entity, module_order=module_order, dependencies=dependencies)


def freeze_controllers(
    *,
    module_order: Sequence[str],
    dependencies: Mapping[str, Sequence[str]] | None = None,
) -> dict[str, type[Any]]:
    """Compose all globally registered controllers and lock the default registry."""
    return _default_registry.freeze(module_order=module_order, dependencies=dependencies)


def global_controller_registrations() -> tuple[
    list[tuple[str, type[Any], str]], list[tuple[str, type[Any], str | None]]
]:
    """Snapshot the global ``@controller`` / ``@extends`` registries.

    Returns ``(owners, mixins)`` where owners are ``(entity, cls, module)``
    and mixins are ``(entity, cls, module | None)``. Production modules
    reach the engine through ``ctx.controllers`` inside
    ``Module.register``; anything here that never reached the frozen engine
    registries is reported by the startup orphan check (warning, or an
    error under the strict switch).
    """
    owners = [
        (entity, item.cls, item.module)
        for entity, items in _default_registry._owners.items()
        for item in items
    ]
    mixins = [
        (entity, item.cls, item.module)
        for entity, items in _default_registry._mixins.items()
        for item in items
    ]
    return owners, mixins


def computed(field: str, **kwargs: Any) -> Callable[[F], F]:
    """Mark a controller method as the computation of ``field``."""

    def deco(fn: F) -> F:
        fn._computed_field = field  # type: ignore[attr-defined]  # registry marker set by decorator
        fn._computed_kwargs = kwargs  # type: ignore[attr-defined]  # registry marker set by decorator
        return fn

    return deco
