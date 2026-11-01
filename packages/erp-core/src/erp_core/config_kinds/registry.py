"""Global registry of configuration kinds (issue #224, ``ARCHITECTURE.md`` §9.11).

The kernel owns the kind interface; the engine lives in the optional
``config_as_code`` module. Kernel-owned kinds (roles, profiles,
customizations, settings, the enabled-modules list) register at import of
:mod:`erp_core.config_kinds.kinds`, in apply order. A module contributes
a kind for its own objects (webhook subscriptions today) by declaring it
in :attr:`Module.config_kinds <erp_core.modules.registration.Module.config_kinds>`;
:func:`~erp_core.modules.registration.register_modules` picks it up at
startup and the config engine picks it up anywhere else through
:func:`ensure_config_kind_contributions` (the CLI never runs module
registration, so the engine resolves contributions itself from the
installed entry points).

A contribution is simply unused when the engine is absent (minimal
build); the engine plans only the kinds it knows, in kernel order first
(dependencies: modules before roles, roles before profiles,
customizations before settings) and contributed kinds after, sorted by
name, so exports are byte-identical no matter which process computed
them.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, Final

from erp_core.config_kinds.model import ConfigKind
from erp_core.modules.errors import ModuleRegistrationError

__all__ = [
    "config_kind_names",
    "ensure_config_kind_contributions",
    "get_config_kind",
    "identify",
    "iter_config_kinds",
    "register_config_kind",
    "registered_config_kinds",
    "unregister_config_kind",
]

#: Kind names are lowercase identifiers (matches the ``kinds`` mapping in
#: ``schemas/config.schema.json``, which the config module owns).
_KIND_NAME: Final = re.compile(r"^[a-z][a-z0-9_]*$")

#: Every known kind by name, in registration order (kernel kinds first:
#: :mod:`erp_core.config_kinds.kinds` registers them in apply order).
_KINDS: dict[str, ConfigKind] = {}

#: Which module contributed each kind (``"core"`` for kernel kinds).
_ATTRIBUTION: dict[str, str] = {}

#: Kernel-owned kind names, in the order they registered (the apply order
#: the engine iterates). Contributions always sort after these, by name.
_KERNEL_ORDER: list[str] = []


def register_config_kind(kind: ConfigKind, *, module: str) -> None:
    """Register one configuration kind (idempotent for the same object).

    Kernel kinds pass ``module="core"``; a module passes its own name
    (normally via :attr:`Module.config_kinds
    <erp_core.modules.registration.Module.config_kinds>`, not by calling
    this directly). Re-registering the identical object is a no-op (the
    API startup registration and the engine's own resolution converge);
    a different object under a taken name fails fast with
    :class:`ModuleRegistrationError`.
    """
    if not isinstance(kind, ConfigKind):
        raise ModuleRegistrationError(
            f"Config kind from module {module!r} must be a ConfigKind, got {type(kind).__name__}."
        )
    if _KIND_NAME.match(kind.name) is None:
        raise ModuleRegistrationError(
            f"Config kind name {kind.name!r} from module {module!r} is invalid "
            "(expected lowercase letters, digits and underscores)."
        )
    if not kind.file:
        raise ModuleRegistrationError(
            f"Config kind {kind.name!r} from module {module!r} needs a file name."
        )
    existing = _KINDS.get(kind.name)
    if existing is not None:
        if existing is kind:
            return
        raise ModuleRegistrationError(
            f"Config kind {kind.name!r} from module {module!r} collides with "
            f"the one contributed by {_ATTRIBUTION.get(kind.name, '?')!r}: "
            "kind names are global, rename one of them."
        )
    _KINDS[kind.name] = kind
    _ATTRIBUTION[kind.name] = module
    if module == "core":
        _KERNEL_ORDER.append(kind.name)


def unregister_config_kind(name: str, *, module: str) -> None:
    """Remove one contributed kind (tests only; kernel kinds stay).

    Lets registry tests and scratch-kind engine tests clean up without
    leaking names into other tests. Removing a kernel kind or a kind
    under the wrong module name fails fast.
    """
    owner = _ATTRIBUTION.get(name)
    if owner is None:
        raise ModuleRegistrationError(f"Unknown config kind {name!r}: nothing to unregister.")
    if owner == "core":
        raise ModuleRegistrationError(
            f"Config kind {name!r} is kernel-owned and cannot be unregistered."
        )
    if owner != module:
        raise ModuleRegistrationError(
            f"Config kind {name!r} belongs to module {owner!r}, not {module!r}."
        )
    del _KINDS[name]
    del _ATTRIBUTION[name]


def get_config_kind(name: str) -> ConfigKind:
    """Return the kind ``name`` (``KeyError`` when unknown)."""
    ensure_config_kind_contributions()
    return _KINDS[name]


def registered_config_kinds() -> Mapping[str, ConfigKind]:
    """Snapshot of every known kind by name (kernel order, then contributions)."""
    return dict(iter_config_kinds())


def iter_config_kinds() -> tuple[tuple[str, ConfigKind], ...]:
    """Every known kind in engine order: kernel kinds, then contributions by name."""
    ensure_config_kind_contributions()
    kernel = [(name, _KINDS[name]) for name in _KERNEL_ORDER if name in _KINDS]
    contributed = sorted(
        ((name, kind) for name, kind in _KINDS.items() if name not in _KERNEL_ORDER),
        key=lambda item: item[0],
    )
    return tuple(kernel + contributed)


def config_kind_names() -> tuple[str, ...]:
    """Every known kind name in engine order (for error messages and the manifest)."""
    return tuple(name for name, _ in iter_config_kinds())


def ensure_config_kind_contributions() -> None:
    """Register contributed kinds from the installed modules (idempotent).

    Reads :attr:`Module.config_kinds
    <erp_core.modules.registration.Module.config_kinds>` off every
    ``erp.modules`` entry point without running module registration, so
    the CLI (which never registers modules) resolves the same kind set
    as the API (which registers at startup). Same-object re-registration
    is a no-op; a genuine collision fails fast.
    """
    from erp_core.modules.discovery import discover_modules

    modules = discover_modules()
    for name in sorted(modules):
        for kind in modules[name].config_kinds:
            register_config_kind(kind, module=name)


def identify(kind_name: str, items: list[dict[str, Any]]) -> list[str]:
    """Assign identifiers to ``items``, disambiguating collisions.

    Two rows may share the natural key (e.g. two ``view_patch`` rows on
    one view written by hand SQL). The base identifier wins for the first
    row in canonical order; the rest gain a fingerprint suffix. The input
    order must be deterministic (export sorts first) so both sides of a
    plan assign the same suffixes.
    """
    kind = get_config_kind(kind_name)
    base_ids = [kind.identifier(item) for item in items]
    counts: dict[str, int] = {}
    assigned: list[str] = []
    for item, base in zip(items, base_ids, strict=True):
        seen = counts.get(base, 0)
        counts[base] = seen + 1
        if seen == 0:
            assigned.append(base)
        else:
            assigned.append(f"{base}#{kind.fingerprint(item)[:8]}")
    return assigned
