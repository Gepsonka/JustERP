"""Stable ``api_prefix`` collision checks (``ARCHITECTURE.md`` §9.11, issue #221).

A module without ``api_prefix`` serves only under ``/api/v1/m/<module>`` (a
name that cannot collide because module names are unique). A module that
declares a stable top-level prefix shares the kernel's URL space, so the
build — and the engine's registry load, and every runtime enable/install —
validates each declared prefix against:

* the reserved default-mount namespace (``/api/v1/m/...``);
* every kernel route (a prefix may not shadow a kernel top-level path);
* every other module's prefix, in both containment directions
  (``/api/v1/webhooks`` vs ``/api/v1/webhooks/hooks`` collide).

A collision names both owners and fails the build (or refuses the enable
with 409); nothing is half-applied. Shape validation (``/api/v1/...``, no
trailing slash) stays in :mod:`erp_core.modules.manifest`.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping

from erp_core.modules.errors import ModuleResolutionError
from erp_core.modules.manifest import ModuleManifest

__all__ = [
    "DEFAULT_MOUNT_BASE",
    "ApiPrefixCollisionError",
    "check_module_prefix",
    "declared_prefixes",
    "validate_api_prefixes",
]

#: Default-mount namespace: every module serves under
#: ``/api/v1/m/<module>`` here, so no stable prefix may live under it.
DEFAULT_MOUNT_BASE = "/api/v1/m"


class ApiPrefixCollisionError(ModuleResolutionError):
    """Two owners claim overlapping ``api_prefix`` URL space (§9.11).

    Raised at build time (``erp build``), at registry load
    (:func:`erp_core.modules.registration.register_modules`), at router
    mount, and at runtime enable/install (refused with 409). Names both
    owners — the two modules, or the module and the kernel route.
    """


def declared_prefixes(manifests: Mapping[str, ModuleManifest]) -> dict[str, str]:
    """``{module: api_prefix}`` for every manifest declaring one, sorted by module."""
    return {
        name: str(manifest.api_prefix)
        for name, manifest in sorted(manifests.items())
        if manifest.api_prefix
    }


def _contains(outer: str, inner: str) -> bool:
    """Whether ``inner`` is ``outer`` or a path below it (segment-aware)."""
    return inner == outer or inner.startswith(outer + "/")


def _check_reserved(module: str, prefix: str) -> None:
    """Reject prefixes inside the default-mount namespace (always mounted)."""
    if _contains(DEFAULT_MOUNT_BASE, prefix):
        raise ApiPrefixCollisionError(
            f"api_prefix {prefix!r} of module {module!r} is reserved: "
            f"{DEFAULT_MOUNT_BASE}/... carries every module's default mount "
            "(§9.11, issue #221); pick a stable top-level path instead."
        )


def _check_kernel(module: str, prefix: str, kernel_paths: Collection[str]) -> None:
    """Reject prefixes shadowing (or shadowed by) a kernel route."""
    for kernel_path in sorted(set(kernel_paths)):
        if _contains(prefix, kernel_path) or _contains(kernel_path, prefix):
            raise ApiPrefixCollisionError(
                f"api_prefix {prefix!r} of module {module!r} collides with "
                f"the kernel route {kernel_path!r}: a stable prefix may not "
                "shadow a kernel top-level path (§9.11, issue #221)."
            )


def validate_api_prefixes(
    manifests: Mapping[str, ModuleManifest],
    kernel_paths: Collection[str] = (),
) -> None:
    """Fail on any ``api_prefix`` collision in ``manifests`` (issue #221).

    :param manifests: Module manifests by name (the kernel is never one).
    :param kernel_paths: Kernel route paths (``APIRoute.path`` values such
        as ``/api/v1/me``); empty when the caller cannot know them (the
        engine registry), in which case only module-module collisions and
        the reserved namespace are checked.
    :raises ApiPrefixCollisionError: Naming both owners of the overlap.
    """
    prefixes = declared_prefixes(manifests)
    for module, prefix in prefixes.items():
        _check_reserved(module, prefix)
    for module, prefix in prefixes.items():
        _check_kernel(module, prefix, kernel_paths)
    names = sorted(prefixes)
    for index, first in enumerate(names):
        for second in names[index + 1 :]:
            first_prefix, second_prefix = prefixes[first], prefixes[second]
            if _contains(first_prefix, second_prefix) or _contains(second_prefix, first_prefix):
                if first_prefix == second_prefix:
                    raise ApiPrefixCollisionError(
                        f"api_prefix {first_prefix!r} is claimed by both "
                        f"{first!r} and {second!r}: each stable prefix needs "
                        "one owner (§9.11, issue #221)."
                    )
                raise ApiPrefixCollisionError(
                    f"api_prefix {first_prefix!r} of module {first!r} collides "
                    f"with api_prefix {second_prefix!r} of module {second!r}: "
                    "stable prefixes may not contain one another "
                    "(§9.11, issue #221)."
                )


def check_module_prefix(
    module: str,
    manifests: Mapping[str, ModuleManifest],
    kernel_paths: Collection[str] = (),
) -> None:
    """Fail when ``module``'s prefix would collide once enabled/installed.

    The single-module entry point for the runtime enable/install paths: the
    caller refuses with 409 before changing anything. A module without
    ``api_prefix`` always passes (``/api/v1/m/<module>`` cannot collide).
    """
    manifest = manifests.get(module)
    if manifest is None or not manifest.api_prefix:
        return
    prefix = str(manifest.api_prefix)
    _check_reserved(module, prefix)
    _check_kernel(module, prefix, kernel_paths)
    for other in sorted(manifests):
        if other == module:
            continue
        other_prefix = manifests[other].api_prefix
        if not other_prefix:
            continue
        if _contains(prefix, str(other_prefix)) or _contains(str(other_prefix), prefix):
            raise ApiPrefixCollisionError(
                f"api_prefix {prefix!r} of module {module!r} collides with "
                f"api_prefix {other_prefix!r} of module {other!r}: stable "
                "prefixes may not overlap (§9.11, issue #221)."
            )
