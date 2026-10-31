"""Module API router registry: ``ctx.routers.add`` with module attribution.

Third-party modules declare routers in code (``ARCHITECTURE.md`` §9.4),
like controllers, hooks and services — no manifest field to learn::

    class Inventory(Module):
        name = "inventory"

        def register(self, ctx: RegistrationContext) -> None:
            ctx.routers.add(api.router)

The API mounts every registration under ``/api/v1/m/<module>`` plus the
optional prefix (``ARCHITECTURE.md`` §10.6). Registration order follows
the resolved module order so overlapping prefixes mount deterministically;
registering the same ``(module, prefix)`` twice is a packaging bug and
fails fast. The registry freezes with the other registries at the end of
:func:`~erp_core.modules.registration.register_modules`.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from fastapi import APIRouter

__all__ = [
    "DuplicateRouterPrefixError",
    "RouterRegistration",
    "RouterRegistry",
    "RouterRegistryError",
]


class RouterRegistryError(Exception):
    """Base error for router registration and freeze violations."""


class DuplicateRouterPrefixError(RouterRegistryError):
    """Two routers claimed the same ``(module, prefix)`` mount point."""


@dataclass(frozen=True, slots=True)
class RouterRegistration:
    """One module router to mount (mounting itself happens in the API app)."""

    module: str
    router: APIRouter
    prefix: str = ""
    tags: tuple[str, ...] = ()


@dataclass
class _RouterEntry:
    registration: RouterRegistration
    sequence: int


@dataclass
class RouterRegistry:
    """Collect module routers with attribution, order and freeze semantics.

    Mirrors the controller/hook/service registries: ``register`` attributes
    each router to its module, ``ordered`` returns registrations in module
    dependency order (then registration order), and ``freeze`` locks the
    registry with the resolved order so late registrations fail loudly.
    """

    _entries: list[_RouterEntry] = field(default_factory=list, init=False, repr=False)
    _frozen: bool = field(default=False, init=False, repr=False)
    _module_order: tuple[str, ...] = field(default=(), init=False, repr=False)
    _sequence: int = field(default=0, init=False, repr=False)

    @property
    def frozen(self) -> bool:
        """Whether :meth:`freeze` locked the registry against new routers."""
        return self._frozen

    def register(
        self,
        router: APIRouter,
        *,
        module: str,
        prefix: str = "",
        tags: tuple[str, ...] = (),
    ) -> RouterRegistration:
        """Collect ``router`` for ``module`` (mounted under ``prefix``).

        :param router: The module's FastAPI router (route paths are relative
            to ``/api/v1/m/<module>`` + ``prefix``).
        :param module: Owning module name (set automatically by ``ctx.routers``).
        :param prefix: Extra mount path, ``""`` or starting with ``"/"``
            without a trailing slash.
        :param tags: Extra OpenAPI tags (the module name is always added).
        :raises RouterRegistryError: The registry is frozen, the prefix is
            malformed, or ``router`` is not an :class:`APIRouter`.
        :raises DuplicateRouterPrefixError: ``module`` already registered
            this ``prefix``.
        """
        if self._frozen:
            raise RouterRegistryError(
                f"RouterRegistry is frozen: module '{module}' cannot register prefix "
                f"{prefix!r} after startup registration finished."
            )
        if not isinstance(router, APIRouter):
            raise RouterRegistryError(
                f"Module '{module}' must register an APIRouter, got "
                f"{type(router).__name__} (prefix {prefix!r})."
            )
        if not module:
            raise RouterRegistryError("Router registration needs a non-empty module name.")
        normalized = _normalize_prefix(module, prefix)
        for entry in self._entries:
            existing = entry.registration
            if existing.module == module and existing.prefix == normalized:
                raise DuplicateRouterPrefixError(
                    f"Module '{module}' already registered prefix {normalized!r}: "
                    "each (module, prefix) mount point must be unique."
                )
        registration = RouterRegistration(
            module=module, router=router, prefix=normalized, tags=tags
        )
        self._entries.append(_RouterEntry(registration=registration, sequence=self._sequence))
        self._sequence += 1
        return registration

    def ordered(self) -> tuple[RouterRegistration, ...]:
        """Registrations in module order, then registration order."""
        rank = {name: index for index, name in enumerate(self._module_order)}
        return tuple(
            entry.registration
            for entry in sorted(
                self._entries,
                key=lambda entry: (
                    rank.get(entry.registration.module, len(rank)),
                    entry.sequence,
                ),
            )
        )

    def freeze(
        self,
        *,
        module_order: tuple[str, ...] | list[str],
        dependencies: dict[str, tuple[str, ...]] | None = None,
    ) -> None:
        """Lock the registry with the resolved module order.

        :raises RouterRegistryError: A registered module is missing from
            ``module_order`` (a wiring bug: every registration ran inside
            the resolved order).
        """
        del dependencies  # routers carry no cross-module dependency checks.
        order = tuple(module_order)
        known = set(order)
        for entry in self._entries:
            if entry.registration.module not in known:
                raise RouterRegistryError(
                    f"Module '{entry.registration.module}' registered routers but is "
                    "missing from the resolved module order."
                )
        self._module_order = order
        self._frozen = True


def _normalize_prefix(module: str, prefix: str) -> str:
    """Validate the mount prefix: ``""`` or ``"/..."`` without trailing slash."""
    if prefix == "":
        return ""
    if not prefix.startswith("/"):
        raise RouterRegistryError(
            f"Module '{module}' declares prefix {prefix!r}: prefixes must be empty "
            'or start with "/" (e.g. "/reports").'
        )
    if len(prefix) > 1 and prefix.endswith("/"):
        raise RouterRegistryError(
            f"Module '{module}' declares prefix {prefix!r}: trailing slashes are "
            "not allowed (FastAPI would serve two URLs for one route)."
        )
    return prefix
