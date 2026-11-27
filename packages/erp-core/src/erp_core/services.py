"""Service registry: modules expose and replace Python services.

Modules expose public Python services under a ``"<module>.<name>"`` key and may
replace another module's service (for example, a custom pricing engine)::

    registry.provide("sales.pricing", DefaultPricing, module="sales")
    registry.override("sales.pricing", ContractPricing, module="contracts")

Rules (enforced at startup by :meth:`ServiceRegistry.freeze`):

- Every service name is provided exactly once; anything else must override.
- ``override`` requires the overriding module to declare a dependency on the
  module that provides the service (the original provider, or the latest
  module in the override chain when overrides are chained).
- The replacement must implement the same interface as the implementation it
  replaces: same public methods with compatible parameter names. Async
  methods must stay async. Checked with :mod:`inspect` because
  :func:`typing.runtime_checkable` protocols only check member presence.
- The registry is built in module dependency order and frozen at startup.
  After :meth:`ServiceRegistry.freeze`, services are read-only; reading with
  :meth:`ServiceRegistry.get` before the freeze raises.
"""

from __future__ import annotations

import inspect
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Any, Literal, TypeVar, overload

__all__ = [
    "DuplicateServiceError",
    "IncompatibleServiceError",
    "RegistryFrozenError",
    "RegistryNotFrozenError",
    "ServiceDependencyError",
    "ServiceError",
    "ServiceRecord",
    "ServiceRegistry",
    "UnknownServiceError",
    "get_service_registry",
    "set_service_registry",
]

_T = TypeVar("_T")

_FIRST_PARAM_NAMES = frozenset({"self", "cls", "mcs"})


class ServiceError(Exception):
    """Base class for all service-registry errors."""


class UnknownServiceError(ServiceError):
    """Raised when overriding, reading, or describing a service nobody provided."""


class DuplicateServiceError(ServiceError):
    """Raised when a service name is provided more than once."""


class ServiceDependencyError(ServiceError):
    """Raised when a module overrides a service without declaring a dependency."""


class IncompatibleServiceError(ServiceError):
    """Raised when a replacement does not implement the provided interface."""


class RegistryNotFrozenError(ServiceError):
    """Raised when reading a service before startup completed (:meth:`freeze`)."""


class RegistryFrozenError(ServiceError):
    """Raised when mutating the registry after it was frozen."""


@dataclass(frozen=True, slots=True)
class ServiceRecord:
    """One step in a service's history: the initial provide plus each override."""

    name: str
    module: str
    impl: object
    kind: Literal["provide", "override"]


class ServiceRegistry:
    """Explicit registry of module services, built in module dependency order.

    The module loader constructs one registry, tells it each module's declared
    dependencies (:meth:`register_module` or the ``module_dependencies``
    constructor argument), then calls :meth:`provide`/:meth:`override` with the
    calling module's name while registering modules in dependency order.
    :meth:`freeze` validates everything (unknown services, double provides,
    missing dependencies, incompatible replacements) and locks the registry;
    after that, :meth:`get` resolves the active implementation.
    """

    def __init__(self, module_dependencies: Mapping[str, Collection[str]] | None = None) -> None:
        self._module_deps: dict[str, frozenset[str]] = {
            name: frozenset(deps) for name, deps in (module_dependencies or {}).items()
        }
        self._records: dict[str, list[ServiceRecord]] = {}
        self._protocols: dict[str, type[Any]] = {}
        self._frozen = False

    @property
    def frozen(self) -> bool:
        """Whether :meth:`freeze` has locked the registry for reads."""
        return self._frozen

    def register_module(self, name: str, depends: Collection[str] = ()) -> None:
        """Record a module's declared dependencies for override checks.

        :raises RegistryFrozenError: If the registry is already frozen.
        """
        if self._frozen:
            raise RegistryFrozenError(
                f"Cannot register module '{name}' after the service registry was frozen."
            )
        self._module_deps[name] = frozenset(depends)

    def provide(
        self,
        name: str,
        impl: object,
        *,
        module: str,
        protocol: type[Any] | None = None,
    ) -> None:
        """Expose a service implementation under ``name`` for module ``module``.

        :param protocol: Optional interface the provider and every override
            must satisfy, in addition to the pairwise chain check.
        :raises RegistryFrozenError: If the registry is already frozen.
        :raises TypeError: If ``protocol`` is not a type.
        """
        if self._frozen:
            raise RegistryFrozenError(
                f"Cannot provide service '{name}' after the service registry was frozen."
            )
        if protocol is not None and not isinstance(protocol, type):
            raise TypeError(
                f"Service '{name}': protocol must be a type, got {type(protocol).__name__}."
            )
        self._records.setdefault(name, []).append(
            ServiceRecord(name=name, module=module, impl=impl, kind="provide")
        )
        if protocol is not None:
            self._protocols[name] = protocol

    def override(self, name: str, impl: object, *, module: str) -> None:
        """Replace the current implementation of ``name`` for module ``module``.

        Compatibility and dependency rules are checked at :meth:`freeze`, so
        that startup reports every problem instead of failing on the first.
        :raises RegistryFrozenError: If the registry is already frozen.
        """
        if self._frozen:
            raise RegistryFrozenError(
                f"Cannot override service '{name}' after the service registry was frozen."
            )
        self._records.setdefault(name, []).append(
            ServiceRecord(name=name, module=module, impl=impl, kind="override")
        )

    def freeze(self) -> None:
        """Validate every service and lock the registry for reads.

        The registry is built in module dependency order, so the last override
        recorded for a service is the active one. Validation is idempotent:
        freezing an already-frozen registry is a no-op.

        :raises UnknownServiceError: An override targets a service nobody provided.
        :raises DuplicateServiceError: A service name was provided more than once.
        :raises ServiceDependencyError: An override lacks a declared dependency
            on the providing module.
        :raises IncompatibleServiceError: A replacement does not implement the
            interface of the implementation it replaces.
        """
        if self._frozen:
            return
        for name, records in self._records.items():
            self._validate_chain(name, records)
        self._frozen = True

    @overload
    def get(self, name: str, protocol: None = ...) -> Any: ...
    @overload
    def get(self, name: str, protocol: type[_T]) -> _T: ...
    def get(self, name: str, protocol: type[Any] | None = None) -> Any:
        """Return the active implementation of ``name``.

        :param protocol: Optional type the result is cast to. When it is a
            runtime-checkable protocol (or class), the implementation is also
            checked against it at runtime.
        :raises RegistryNotFrozenError: If the registry is not frozen yet.
        :raises UnknownServiceError: If no module provided ``name``.
        :raises IncompatibleServiceError: If ``protocol`` is given and the
            active implementation does not satisfy it.
        """
        if not self._frozen:
            raise RegistryNotFrozenError(
                f"Cannot get service '{name}' before the service registry is frozen: "
                "call freeze() at startup after all modules are registered."
            )
        records = self._records.get(name)
        if not records:
            raise UnknownServiceError(f"Unknown service '{name}': no module has provided it.")
        impl: Any = records[-1].impl
        if protocol is not None:
            self._check_protocol(name, impl, protocol)
        return impl

    def optional(self, name: str, protocol: type[Any] | None = None) -> Any | None:
        """Return the active implementation of ``name``, or ``None`` when absent.

        Never raises for an absent provider (``ARCHITECTURE.md`` §9.12:
        ``ctx.services.optional(name)`` degrades instead of failing): an
        unfrozen registry, an unknown service, or an implementation that
        does not satisfy ``protocol`` all read as ``None``. Use :meth:`get`
        when the service is a hard requirement and a startup-shaped error
        is what the caller needs.
        """
        if not self._frozen:
            return None
        records = self._records.get(name)
        if not records:
            return None
        impl: Any = records[-1].impl
        if protocol is not None:
            try:
                self._check_protocol(name, impl, protocol)
            except IncompatibleServiceError:
                return None
        return impl

    def names(self, *, prefix: str = "") -> tuple[str, ...]:
        """Every provided service name, sorted (optionally by ``prefix``).

        Used by kernel catalogs that enumerate an optional seam without
        naming the modules behind it (tax providers, country packs).
        """
        return tuple(sorted(name for name in self._records if name.startswith(prefix)))

    def history(self, name: str) -> tuple[str, ...]:
        """Return the module names behind ``name``: provider first, then overriders.

        Useful for startup logs and for diagnosing which module won.
        :raises UnknownServiceError: If no module provided ``name``.
        """
        records = self._records.get(name)
        if not records:
            raise UnknownServiceError(f"Unknown service '{name}': no module has provided it.")
        return tuple(record.module for record in records)

    def _validate_chain(self, name: str, records: list[ServiceRecord]) -> None:
        first = records[0]
        if first.kind == "override":
            raise UnknownServiceError(
                f"Cannot override unknown service '{name}' from module "
                f"'{first.module}': no module has provided it "
                "(misspelled name, or the provider is not installed?)."
            )
        for record in records[1:]:
            if record.kind == "provide":
                raise DuplicateServiceError(
                    f"Service '{name}' provided twice: by module '{first.module}' "
                    f"and module '{record.module}'. Each service name may be "
                    "provided once; other modules must use override()."
                )
        protocol = self._protocols.get(name)
        if protocol is not None:
            mismatches = _structural_mismatches(protocol, first.impl)
            if mismatches:
                raise IncompatibleServiceError(
                    f"Service '{name}' provided by module '{first.module}' does not "
                    f"satisfy its declared protocol {protocol.__name__}: " + "; ".join(mismatches)
                )
        previous = first
        for record in records[1:]:
            self._check_dependency(name, record, previous, first.module)
            mismatches = _structural_mismatches(previous.impl, record.impl)
            if mismatches:
                raise IncompatibleServiceError(
                    f"Module '{record.module}' override of service '{name}' "
                    f"(provided by '{first.module}') is incompatible: " + "; ".join(mismatches)
                )
            previous = record

    def _check_dependency(
        self, name: str, record: ServiceRecord, previous: ServiceRecord, provider: str
    ) -> None:
        """Require a declared dependency on the provider or the replaced module."""
        depends = self._module_deps.get(record.module, frozenset())
        if record.module != previous.module and (previous.module in depends or provider in depends):
            return
        raise ServiceDependencyError(
            f"Module '{record.module}' cannot override service '{name}': "
            f"it does not declare a dependency on providing module "
            f"'{previous.module}'. Add it to the module's depends."
        )

    def _check_protocol(self, name: str, impl: Any, protocol: type[Any]) -> None:
        try:
            satisfied = isinstance(impl, protocol)
        except TypeError:
            satisfied = not _structural_mismatches(protocol, impl)
        if not satisfied:
            label = getattr(protocol, "__name__", str(protocol))
            raise IncompatibleServiceError(
                f"Service '{name}' implementation {type(impl).__name__} does not satisfy {label}."
            )


_process_services: ServiceRegistry | None = None


def get_service_registry() -> ServiceRegistry:
    """The process-wide service registry (empty until startup sets it).

    Reads through :meth:`ServiceRegistry.optional` never raise, so worker
    and request code can use this before the engine finished booting and
    simply see every service as absent.
    """
    global _process_services
    if _process_services is None:
        _process_services = ServiceRegistry()
    return _process_services


def set_service_registry(registry: ServiceRegistry | None) -> None:
    """Override the process-wide service registry (startup, tests)."""
    global _process_services
    _process_services = registry


def _contract_members(contract: object) -> dict[str, Any]:
    """Return the public members of a provider, protocol, or implementation."""
    members: dict[str, Any] = {}
    for member_name in dir(contract):
        if member_name.startswith("_"):
            continue
        try:
            members[member_name] = getattr(contract, member_name)
        except AttributeError:  # pragma: no cover - dir/getattr race
            continue
    return members


def _structural_mismatches(contract: object, impl: object) -> list[str]:
    """List how ``impl`` fails to implement ``contract``'s public interface.

    An empty list means compatible: every public method of the contract exists
    on the implementation with a compatible signature (same accepted
    arguments; async stays async), and every public data member exists.
    """
    mismatches: list[str] = []
    expected_members = _contract_members(contract)
    for member_name, expected in expected_members.items():
        try:
            actual = getattr(impl, member_name)
        except AttributeError:
            mismatches.append(f"missing member '{member_name}'")
            continue
        if not _is_routine(expected):
            continue  # data members only need to exist
        if not _is_routine(actual):
            mismatches.append(f"member '{member_name}' is not callable")
            continue
        reason = _signature_mismatch(member_name, expected, actual)
        if reason is not None:
            mismatches.append(reason)
    return mismatches


def _is_routine(value: Any) -> bool:
    return inspect.isroutine(value)


def _drop_first_self(params: list[inspect.Parameter]) -> list[inspect.Parameter]:
    if params and params[0].name in _FIRST_PARAM_NAMES:
        return params[1:]
    return params


def _signature_mismatch(method: str, expected: Any, actual: Any) -> str | None:
    """Compare two callables; return a reason string, or None if compatible."""
    try:
        expected_sig = inspect.signature(expected)
        actual_sig = inspect.signature(actual)
    except (TypeError, ValueError):
        return None  # builtins without signatures: presence check is enough
    if inspect.iscoroutinefunction(expected) != inspect.iscoroutinefunction(actual):
        kind = "async" if inspect.iscoroutinefunction(expected) else "sync"
        return f"method '{method}' must be {kind} like the provided implementation"
    expected_params = _drop_first_self(list(expected_sig.parameters.values()))
    actual_params = _drop_first_self(list(actual_sig.parameters.values()))
    by_name = {param.name: param for param in actual_params}

    for param in expected_params:
        if param.kind is inspect.Parameter.VAR_POSITIONAL:
            if not any(p.kind is inspect.Parameter.VAR_POSITIONAL for p in actual_params):
                return f"method '{method}' must accept *{param.name}"
            continue
        if param.kind is inspect.Parameter.VAR_KEYWORD:
            if not any(p.kind is inspect.Parameter.VAR_KEYWORD for p in actual_params):
                return f"method '{method}' must accept **{param.name}"
            continue
        other = by_name.get(param.name)
        if other is None:
            if (
                any(p.kind is inspect.Parameter.VAR_KEYWORD for p in actual_params)
                and param.kind is inspect.Parameter.KEYWORD_ONLY
            ):
                continue
            return f"method '{method}' is missing parameter '{param.name}'"
        if (
            other.kind != param.kind
            and not (
                param.kind is inspect.Parameter.POSITIONAL_OR_KEYWORD
                and other.kind is inspect.Parameter.POSITIONAL_ONLY
            )
            and not (
                param.kind is inspect.Parameter.POSITIONAL_ONLY
                and other.kind is inspect.Parameter.POSITIONAL_OR_KEYWORD
            )
        ):
            return f"method '{method}' parameter '{param.name}' has an incompatible kind"
        if param.default is not inspect.Parameter.empty and (
            other.default is inspect.Parameter.empty
        ):
            return f"method '{method}' parameter '{param.name}' must keep its default value"

    for param in actual_params:
        if param.kind in (
            inspect.Parameter.VAR_POSITIONAL,
            inspect.Parameter.VAR_KEYWORD,
        ):
            continue
        if param.default is inspect.Parameter.empty and param.name not in {
            p.name for p in expected_params
        }:
            return f"method '{method}' adds a required parameter '{param.name}'"
    return None
