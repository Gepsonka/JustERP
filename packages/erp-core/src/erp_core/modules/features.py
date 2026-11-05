"""Feature dependencies with graceful degradation (``ARCHITECTURE.md`` §9.12).

Modules depend on each other either hard (``depends``) or by feature: a
module declares ``provides.features`` for what it offers and ``uses`` for
what it would like to call, and keeps working when a provider is absent —
the affected functionality degrades instead of failing.

Pieces, from static to runtime:

- :func:`resolve_feature_providers` maps every provided feature id to its
  single owning module from manifests alone (duplicates fail the build).
- :class:`FeatureRegistry` is the process-wide registry: ``register_modules``
  pre-registers manifest-declared features, providers add callables and
  Python availability probes from ``Module.register`` via ``ctx.features``.
- :func:`resolve_feature_status` computes availability — provider in the
  build, enabled for the tenant, ``available_when`` checks pass — and
  :class:`FeaturesView` is the tenant-scoped facade behind ``ctx.features``:
  ``available(id)`` / ``call(id, ..., fallback=...)`` never raise for an
  absent provider (``call`` returns a typed :class:`FeatureSkipped` unless
  the fallback is ``error``, which raises :class:`FeatureUnavailable`).
- :func:`build_degradation` is the static report behind ``erp modules check``
  and ``erp build``: every ``uses`` entry with no provider in the build,
  its fallback, and which module would provide it.

Availability results are cached per process and tenant
(:func:`invalidate_feature_cache`); the API calls it when modules are
enabled or disabled and piggybacks the compiled-metadata ``NOTIFY``
invalidation, so a configuration change refreshes the cache.
"""

from __future__ import annotations

import inspect
import logging
import os
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

from erp_core import errors
from erp_core.modules.errors import DuplicateFeatureError, ModuleRegistrationError
from erp_core.modules.manifest import (
    FEATURE_ID_PATTERN,
    AvailableWhen,
    FeatureFallback,
    ModuleManifest,
)

__all__ = [
    "FEATURE_CACHE_TTL_SECONDS",
    "AvailabilityProbe",
    "DegradationEntry",
    "EnabledLoader",
    "FeatureRecord",
    "FeatureRegistry",
    "FeatureSkipped",
    "FeatureStatus",
    "FeaturesView",
    "SettingsReader",
    "build_degradation",
    "features_for",
    "format_degradation",
    "get_feature_manifests",
    "get_feature_registry",
    "invalidate_feature_cache",
    "is_skipped",
    "resolve_feature_providers",
    "resolve_feature_status",
    "set_feature_manifests",
    "set_feature_registry",
]

logger = logging.getLogger(__name__)

#: The kernel: always present, never a module (§9.11). Named ``core`` for
#: metadata identity (``core.Company``); never listed among modules,
#: never in ``meta.installed_module`` or ``meta.tenant_module``.
KERNEL_MODULE = "core"

#: Fallbacks that degrade instead of raising (§9.12).
_FALLBACKS: tuple[str, ...] = ("skip", "log", "error")

#: Features whose ``log`` fallback already warned, once per process.
_warned_log_features: set[tuple[str | None, str]] = set()

#: Process-wide registries, set at startup by ``register_modules`` callers.
_process_registry: FeatureRegistry | None = None
_process_manifests: dict[str, ModuleManifest] | None = None

#: How long a cached verdict stays valid. A module enabled, disabled or reconfigured by another
#: process (the CLI, another API replica, a worker) cannot invalidate this process's cache, so the
#: TTL bounds how stale a verdict gets; in-process changes still invalidate at once
#: (:func:`invalidate_feature_cache`).
FEATURE_CACHE_TTL_SECONDS: float = 15.0

#: Availability cache: ``(tenant_id, feature) -> (generation, expires_at, status)``.
_status_cache: dict[tuple[str, str], tuple[int, float, FeatureStatus]] = {}
_cache_generation: int = 0

#: Provider of a feature: ``fn`` runs the capability (``None`` for
#: availability-only flags such as the kernel's view renderers).
FeatureFn = Callable[..., Any]

#: Optional Python availability probe: ``tenant_id`` in, truthy out.
AvailabilityProbe = Callable[[str], bool | Awaitable[bool]]

#: Reads one tenant setting by name (``available_when: [{setting: ...}]``).
SettingsReader = Callable[[str, str], Any | Awaitable[Any]]

#: Loads the tenant's enabled module names (called once per cache miss).
EnabledLoader = Callable[[], Awaitable[set[str]]]


@dataclass(frozen=True, slots=True)
class FeatureRecord:
    """One provided feature: its module, callable, and availability checks."""

    feature: str
    module: str
    fn: FeatureFn | None = None
    available_when: tuple[AvailableWhen, ...] = ()
    probe: AvailabilityProbe | None = None


@dataclass(frozen=True, slots=True)
class FeatureStatus:
    """Computed availability of one feature for one tenant (§9.12)."""

    feature: str
    available: bool
    provider: str | None = None
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class FeatureSkipped:
    """Typed ``call`` result when the provider is absent (never raises).

    ``fallback`` is the contract that produced this result (``skip`` or
    ``log``); ``reason`` is the provider's unavailability reason, so the
    caller can explain the degradation it already applied.
    """

    feature: str
    fallback: str
    reason: str | None = None


def is_skipped(result: Any) -> bool:
    """Whether a :meth:`FeaturesView.call` result is a graceful skip."""
    return isinstance(result, FeatureSkipped)


@dataclass(frozen=True, slots=True)
class DegradationEntry:
    """One ``uses`` entry with no provider in the resolved set (§9.12).

    ``providers`` names the modules that would provide the feature (from
    the wider catalog when the resolved set has none, so the report can
    say which module to add); empty when nobody in the distribution
    provides it — the point of ``uses`` is that this is allowed.
    """

    module: str
    feature: str
    fallback: FeatureFallback
    reason: str | None
    providers: tuple[str, ...] = ()


def _check_feature_id(feature: str, *, what: str) -> None:
    if not isinstance(feature, str) or not FEATURE_ID_PATTERN.match(feature):
        raise ModuleRegistrationError(
            f"{what} {feature!r} is not a valid feature id (expected "
            "'<owner>.<capability>', lowercase with dots and underscores, "
            "e.g. 'notifications.send')."
        )


def resolve_feature_providers(
    manifests: Mapping[str, ModuleManifest],
) -> dict[str, str]:
    """Map every provided feature id to its single owning module.

    :raises DuplicateFeatureError: Two modules provide the same id; the
        message names both, so the manifests get fixed instead of the
        load order silently deciding.
    """
    providers: dict[str, str] = {}
    for name in sorted(manifests):
        for feature in manifests[name].provides_features:
            owner = providers.get(feature)
            if owner is not None:
                raise DuplicateFeatureError(
                    f"Feature {feature!r} is provided twice: by module {owner!r} "
                    f"and module {name!r}. Each feature id has exactly one "
                    "provider; remove it from one modules/*/module.yaml."
                )
            providers[feature] = name
    return providers


class FeatureRegistry:
    """Process-wide feature providers, built at startup, read-only after.

    ``register_modules`` pre-registers every manifest-declared feature,
    then each provider's ``Module.register`` adds its callable and Python
    probe through ``ctx.features.provide`` (same-module re-provides merge;
    cross-module duplicates fail). :meth:`freeze` locks the registry;
    reads never raise — an unknown feature simply has no provider.
    """

    def __init__(self) -> None:
        self._records: dict[str, FeatureRecord] = {}
        self._frozen = False

    @property
    def frozen(self) -> bool:
        """Whether :meth:`freeze` has locked the registry."""
        return self._frozen

    def provide(
        self,
        feature: str,
        *,
        module: str,
        fn: FeatureFn | None = None,
        available_when: tuple[AvailableWhen, ...] = (),
        probe: AvailabilityProbe | None = None,
    ) -> None:
        """Offer ``feature`` from ``module`` (merging same-module repeats).

        :raises ModuleRegistrationError: The id is malformed or the
            registry is already frozen.
        :raises DuplicateFeatureError: Another module provides ``feature``.
        """
        _check_feature_id(feature, what="Cannot provide feature")
        if self._frozen:
            raise ModuleRegistrationError(
                f"Cannot provide feature {feature!r} after the feature registry was frozen."
            )
        existing = self._records.get(feature)
        if existing is not None and existing.module != module:
            raise DuplicateFeatureError(
                f"Feature {feature!r} is provided twice: by module "
                f"{existing.module!r} and module {module!r}. Each feature id "
                "has exactly one provider."
            )
        checks = tuple(available_when)
        if existing is not None:
            merged_checks = existing.available_when + tuple(
                check for check in checks if check not in existing.available_when
            )
            self._records[feature] = FeatureRecord(
                feature=feature,
                module=module,
                fn=fn if fn is not None else existing.fn,
                available_when=merged_checks,
                probe=probe if probe is not None else existing.probe,
            )
            return
        self._records[feature] = FeatureRecord(
            feature=feature, module=module, fn=fn, available_when=checks, probe=probe
        )

    def freeze(self) -> None:
        """Lock the registry for reads (idempotent)."""
        self._frozen = True

    def provider_of(self, feature: str) -> FeatureRecord | None:
        """The record behind ``feature``, or ``None`` when nobody provides it."""
        return self._records.get(feature)

    def provider_module(self, feature: str) -> str | None:
        """The module providing ``feature``, or ``None`` when absent."""
        record = self._records.get(feature)
        return record.module if record is not None else None

    def features(self) -> tuple[str, ...]:
        """Every provided feature id, sorted."""
        return tuple(sorted(self._records))


def get_feature_registry() -> FeatureRegistry:
    """The process-wide registry (an empty one until startup sets it)."""
    global _process_registry
    if _process_registry is None:
        _process_registry = FeatureRegistry()
    return _process_registry


def set_feature_registry(registry: FeatureRegistry | None) -> None:
    """Override the process-wide registry (startup, tests)."""
    global _process_registry
    _process_registry = registry
    invalidate_feature_cache()


def get_feature_manifests() -> Mapping[str, ModuleManifest]:
    """Process-wide manifests for ``uses`` fallback lookup (empty until set)."""
    return _process_manifests if _process_manifests is not None else {}


def set_feature_manifests(manifests: Mapping[str, ModuleManifest] | None) -> None:
    """Override the process-wide manifests (startup, tests)."""
    global _process_manifests
    _process_manifests = dict(manifests) if manifests is not None else None
    invalidate_feature_cache()


def invalidate_feature_cache(tenant_id: str | None = None) -> None:
    """Refresh cached availability: everything, or one tenant's entries.

    Called when modules are enabled or disabled and on configuration
    reload (the API piggybacks the compiled-metadata ``NOTIFY``), so the
    next check recomputes instead of serving a stale verdict.
    """
    global _cache_generation
    if tenant_id is None:
        _cache_generation += 1
        _status_cache.clear()
        return
    for key in [key for key in _status_cache if key[0] == tenant_id]:
        del _status_cache[key]


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


async def resolve_feature_status(
    feature: str,
    *,
    tenant_id: str,
    registry: FeatureRegistry | None = None,
    enabled: set[str] | None = None,
    enabled_loader: EnabledLoader | None = None,
    settings_reader: SettingsReader | None = None,
    config_getter: Callable[[str], str | None] | None = None,
) -> FeatureStatus:
    """Compute whether ``feature`` is available for ``tenant_id`` (§9.12).

    Available means: a provider is in the build, it is enabled for the
    tenant (the kernel always is), and its ``available_when`` checks plus
    its Python probe all pass. Results are cached per process and tenant;
    call :func:`invalidate_feature_cache` when enablement or
    configuration changes in this process; changes made by other processes
    show up after ``FEATURE_CACHE_TTL_SECONDS``.

    :raises errors.ValidationError: ``feature`` is not a well-formed id.
    """
    if not isinstance(feature, str) or not FEATURE_ID_PATTERN.match(feature):
        raise errors.ValidationError(
            f"Unknown feature {feature!r}: expected '<owner>.<capability>' "
            "(lowercase with dots and underscores, e.g. 'notifications.send')."
        )
    active = registry if registry is not None else get_feature_registry()
    cache_key = (tenant_id, feature)
    if enabled is None:
        cached = _status_cache.get(cache_key)
        if cached is not None and cached[0] == _cache_generation and cached[1] > time.monotonic():
            return cached[2]
    record = active.provider_of(feature)
    if record is None:
        return _store(
            cache_key,
            enabled is None,
            FeatureStatus(
                feature=feature,
                available=False,
                reason=f"no module in this build provides feature {feature!r}",
            ),
        )
    if record.module != KERNEL_MODULE:
        enabled_set = enabled
        if enabled_set is None:
            if enabled_loader is None:
                enabled_set = set()
            else:
                enabled_set = await enabled_loader()
        if record.module not in enabled_set:
            return _store(
                cache_key,
                enabled is None,
                FeatureStatus(
                    feature=feature,
                    available=False,
                    provider=record.module,
                    reason=(
                        f"module {record.module!r} provides feature {feature!r} "
                        "but is not enabled for this tenant"
                    ),
                ),
            )
    get_config = config_getter if config_getter is not None else os.environ.get
    for check in record.available_when:
        if check.kind == "config":
            try:
                configured = get_config(check.name)
            except Exception:
                configured = None
            if not configured:
                return _store(
                    cache_key,
                    enabled is None,
                    FeatureStatus(
                        feature=feature,
                        available=False,
                        provider=record.module,
                        reason=(
                            f"feature {feature!r} needs configuration {check.name!r} to be set"
                        ),
                    ),
                )
        elif check.kind == "python_import":
            # Issue #253: a missing Python import (e.g. weasyprint without
            # Pango) degrades instead of failing, with an actionable reason.
            try:
                import importlib.util as _importlib_util

                found = _importlib_util.find_spec(check.name) is not None
            except Exception:
                found = False
            if not found:
                return _store(
                    cache_key,
                    enabled is None,
                    FeatureStatus(
                        feature=feature,
                        available=False,
                        provider=record.module,
                        reason=(
                            f"feature {feature!r} needs Python package "
                            f"{check.name!r} to be installed (a system library "
                            f"it needs, e.g. Pango, may be missing; rebuild "
                            f"the image with the module included or set "
                            f"PRINTING_PDF_BACKEND=test-double for development)"
                        ),
                    ),
                )
        elif check.kind == "system_library":
            try:
                import ctypes.util as _ctypes_util

                found_lib = _ctypes_util.find_library(check.name) is not None
            except Exception:
                found_lib = False
            if not found_lib:
                return _store(
                    cache_key,
                    enabled is None,
                    FeatureStatus(
                        feature=feature,
                        available=False,
                        provider=record.module,
                        reason=(
                            f"feature {feature!r} needs system library "
                            f"{check.name!r} to be installed (rebuild the "
                            f"image with the module included; system "
                            f"libraries cannot be installed at runtime)"
                        ),
                    ),
                )
        else:
            value: Any = None
            if settings_reader is not None:
                try:
                    value = await _maybe_await(settings_reader(tenant_id, check.name))
                except Exception:
                    value = None
            if not value:
                return _store(
                    cache_key,
                    enabled is None,
                    FeatureStatus(
                        feature=feature,
                        available=False,
                        provider=record.module,
                        reason=(f"feature {feature!r} needs setting {check.name!r} to be set"),
                    ),
                )
    if record.probe is not None:
        try:
            passed = await _maybe_await(record.probe(tenant_id))
        except Exception:
            passed = False
        if not passed:
            return _store(
                cache_key,
                enabled is None,
                FeatureStatus(
                    feature=feature,
                    available=False,
                    provider=record.module,
                    reason=(f"module {record.module!r} reports feature {feature!r} unavailable"),
                ),
            )
    return _store(
        cache_key,
        enabled is None,
        FeatureStatus(feature=feature, available=True, provider=record.module),
    )


def _store(key: tuple[str, str], cacheable: bool, status: FeatureStatus) -> FeatureStatus:
    if cacheable:
        _status_cache[key] = (
            _cache_generation,
            time.monotonic() + FEATURE_CACHE_TTL_SECONDS,
            status,
        )
    return status


class FeaturesView:
    """Tenant-scoped facade behind ``ctx.features`` (§9.12).

    Construct with the tenant plus how to load its enabled modules
    (``enabled`` for tests, ``enabled_loader`` for request code); every
    other knob defaults to the process-wide singletons. :meth:`available`
    and :meth:`call` never raise for an absent provider.
    """

    def __init__(
        self,
        *,
        tenant_id: str,
        calling_module: str | None = None,
        registry: FeatureRegistry | None = None,
        manifests: Mapping[str, ModuleManifest] | None = None,
        enabled: set[str] | frozenset[str] | None = None,
        enabled_loader: EnabledLoader | None = None,
        settings_reader: SettingsReader | None = None,
        config_getter: Callable[[str], str | None] | None = None,
    ) -> None:
        self._tenant_id = tenant_id
        self._calling_module = calling_module
        self._registry = registry
        self._manifests = manifests
        self._enabled = frozenset(enabled) if enabled is not None else None
        self._enabled_loader = enabled_loader
        self._settings_reader = settings_reader
        self._config_getter = config_getter

    @property
    def tenant_id(self) -> str:
        """The tenant every check is scoped to."""
        return self._tenant_id

    @property
    def calling_module(self) -> str | None:
        """The module whose ``uses`` fallbacks :meth:`call` honors, if bound."""
        return self._calling_module

    def for_module(self, module: str) -> FeaturesView:
        """Bind this view to ``module`` so :meth:`call` honors its ``uses``."""
        return FeaturesView(
            tenant_id=self._tenant_id,
            calling_module=module,
            registry=self._registry,
            manifests=self._manifests,
            enabled=self._enabled,
            enabled_loader=self._enabled_loader,
            settings_reader=self._settings_reader,
            config_getter=self._config_getter,
        )

    def _active_registry(self) -> FeatureRegistry:
        return self._registry if self._registry is not None else get_feature_registry()

    def _active_manifests(self) -> Mapping[str, ModuleManifest]:
        return self._manifests if self._manifests is not None else get_feature_manifests()

    async def status(self, feature: str) -> FeatureStatus:
        """Full availability verdict for ``feature`` (cached per tenant)."""
        return await resolve_feature_status(
            feature,
            tenant_id=self._tenant_id,
            registry=self._active_registry(),
            enabled=set(self._enabled) if self._enabled is not None else None,
            enabled_loader=self._enabled_loader,
            settings_reader=self._settings_reader,
            config_getter=self._config_getter,
        )

    async def available(self, feature: str) -> bool:
        """Whether ``feature`` is available for this tenant (never raises)."""
        return (await self.status(feature)).available

    async def call(
        self,
        feature: str,
        *args: Any,
        fallback: FeatureFallback | None = None,
        **kwargs: Any,
    ) -> Any:
        """Call the provider's callable, degrading gracefully when absent.

        When the feature is available the provider's return value passes
        through (``None`` for availability-only flags). When it is not,
        the fallback contract applies: ``skip`` returns a typed
        :class:`FeatureSkipped` (plus a once-per-process warning for
        ``log``); ``error`` raises :class:`FeatureUnavailable` because
        that code path cannot work without the feature. The fallback
        defaults to the calling module's ``uses`` entry, then ``skip``.

        :raises errors.ValidationError: ``fallback`` is not a known contract.
        :raises errors.FeatureUnavailable: The provider is absent and the
            fallback is ``error``.
        """
        if fallback is not None and fallback not in _FALLBACKS:
            raise errors.ValidationError(
                f"Unknown feature fallback {fallback!r}: expected one of 'skip', 'log' or 'error'."
            )
        verdict = await self.status(feature)
        if verdict.available:
            record = self._active_registry().provider_of(feature)
            fn = record.fn if record is not None else None
            if fn is None:
                return None
            return await _maybe_await(fn(*args, **kwargs))
        contract = fallback if fallback is not None else self._uses_fallback(feature)
        if contract == "error":
            raise errors.FeatureUnavailable(
                f"Feature {feature!r} is unavailable: {verdict.reason}. "
                + (
                    f"Enable module {verdict.provider!r} to provide it."
                    if verdict.provider is not None
                    else "No module in this build provides it."
                ),
                feature=feature,
                provider=verdict.provider,
                reason=verdict.reason,
            )
        if contract == "log":
            _warn_once(self._calling_module, feature, verdict.reason)
        return FeatureSkipped(feature=feature, fallback=contract, reason=verdict.reason)

    def _uses_fallback(self, feature: str) -> FeatureFallback:
        if self._calling_module is not None:
            manifest = self._active_manifests().get(self._calling_module)
            if manifest is not None:
                for use in manifest.uses:
                    if use.feature == feature:
                        return use.fallback
        return "skip"


def _warn_once(module: str | None, feature: str, reason: str | None) -> None:
    key = (module, feature)
    if key in _warned_log_features:
        return
    _warned_log_features.add(key)
    logger.warning(
        "Feature %r unavailable for module %r (%s); degrading gracefully.",
        feature,
        module or "<unbound>",
        reason or "no provider in this build",
    )


def features_for(
    tenant_id: str,
    *,
    calling_module: str | None = None,
    registry: FeatureRegistry | None = None,
    manifests: Mapping[str, ModuleManifest] | None = None,
    enabled: set[str] | frozenset[str] | None = None,
    enabled_loader: EnabledLoader | None = None,
    settings_reader: SettingsReader | None = None,
    config_getter: Callable[[str], str | None] | None = None,
) -> FeaturesView:
    """Build a tenant-scoped :class:`FeaturesView` (requests, hooks, workers)."""
    return FeaturesView(
        tenant_id=tenant_id,
        calling_module=calling_module,
        registry=registry,
        manifests=manifests,
        enabled=enabled,
        enabled_loader=enabled_loader,
        settings_reader=settings_reader,
        config_getter=config_getter,
    )


def build_degradation(
    selected: Mapping[str, ModuleManifest],
    *,
    catalog: Mapping[str, ModuleManifest] | None = None,
) -> tuple[DegradationEntry, ...]:
    """Static degradation report: every ``uses`` with no provider in ``selected``.

    ``catalog`` is the wider distribution the report suggests additions
    from (defaults to ``selected`` itself, so ``providers`` stays empty
    for truly unknown features). A ``uses`` of a feature nobody provides
    is allowed — that is the point — so this returns entries, never errors.

    :raises DuplicateFeatureError: Two modules provide the same id (a
        build error, reported alongside, not inside, the degradation).
    """
    provided = resolve_feature_providers(selected)
    # The kernel is always present (§9.11): its features never degrade.
    try:
        from erp_core.kernel import KERNEL_FEATURES
        from erp_core.kernel import KERNEL_NAME as _KERNEL

        for feature in KERNEL_FEATURES:
            provided.setdefault(feature, _KERNEL)
    except ImportError:
        pass
    wider = catalog if catalog is not None else selected
    catalog_providers: dict[str, list[str]] = {}
    for name in sorted(wider):
        for feature in wider[name].provides_features:
            catalog_providers.setdefault(feature, []).append(name)
    entries: list[DegradationEntry] = []
    for name in sorted(selected):
        for use in selected[name].uses:
            if use.feature in provided:
                continue
            entries.append(
                DegradationEntry(
                    module=name,
                    feature=use.feature,
                    fallback=use.fallback,
                    reason=use.reason,
                    providers=tuple(catalog_providers.get(use.feature, ())),
                )
            )
    return tuple(entries)


def format_degradation(entries: tuple[DegradationEntry, ...]) -> str:
    """Human-readable lines for ``erp modules check`` and ``erp build``."""
    if not entries:
        return "all feature dependencies are met: every 'uses' entry has a provider."
    lines = ["feature degradation: modules running with reduced functionality:"]
    for entry in entries:
        if entry.providers:
            hint = f"add module(s) {', '.join(entry.providers)} to provide it"
        else:
            hint = "no module in this distribution provides it"
        what = {
            "skip": "silently skipped",
            "log": "skipped with a warning",
            "error": "fails when that code path runs",
        }[entry.fallback]
        lines.append(
            f"  - module {entry.module!r} uses {entry.feature!r} (unavailable: "
            f"{what}; {hint})" + (f" — {entry.reason}" if entry.reason else "")
        )
    return "\n".join(lines)
