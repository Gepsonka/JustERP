"""Router registry: ordering, freezing, duplicate prefixes (issue #32)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

import pytest
from erp_core.modules.manifest import ModuleManifest
from erp_core.modules.registration import (
    Module,
    ModuleEntry,
    RegistrationContext,
    register_modules,
)
from erp_core.modules.routers import (
    DuplicateRouterPrefixError,
    RouterRegistry,
    RouterRegistryError,
)
from fastapi import APIRouter


def make_manifest(name: str, depends: tuple[str, ...] = ()) -> ModuleManifest:
    return ModuleManifest(name=name, version="1.0.0", depends=depends)


def stub_entry(
    name: str,
    depends: tuple[str, ...] = (),
    register: Callable[[RegistrationContext], Awaitable[None] | None] | None = None,
) -> ModuleEntry:
    """A module whose ``register`` records its own name, then delegates."""

    calls: list[str] = []

    class _Stub(Module):
        def register(self, ctx: RegistrationContext) -> Awaitable[None] | None:
            calls.append(ctx.module)
            if register is not None:
                return register(ctx)
            return None

    _Stub.name = name
    entry = ModuleEntry(manifest=make_manifest(name, depends), module=_Stub())
    entry.module.__dict__["_test_calls"] = calls
    return entry


def entry_calls(entry: ModuleEntry) -> list[str]:
    return list(entry.module.__dict__["_test_calls"])


async def test_routers_collect_in_module_order() -> None:
    """Routers mount in dependency order, like every other registry."""

    def _add(prefix: str) -> Callable[[RegistrationContext], None]:
        def _register(ctx: RegistrationContext) -> None:
            ctx.routers.add(APIRouter(), prefix=prefix)

        return _register

    entries = {
        "sales": stub_entry("sales", ("partners",), register=_add("/sales")),
        "partners": stub_entry("partners", ("core",), register=_add("/partners")),
        "core": stub_entry("core", register=_add("/core")),
    }

    result = await register_modules(entries)

    assert [reg.module for reg in result.routers] == ["core", "partners", "sales"]
    assert [reg.prefix for reg in result.routers] == ["/core", "/partners", "/sales"]
    assert entry_calls(entries["core"]) == ["core"]


async def test_routers_isolated_between_registrations() -> None:
    """Registries do not leak across ``register_modules`` calls."""

    def _add(ctx: RegistrationContext) -> None:
        ctx.routers.add(APIRouter(), prefix="/once")

    first = await register_modules({"core": stub_entry("core", register=_add)})
    second = await register_modules({"core": stub_entry("core")})

    assert len(first.routers) == 1
    assert second.routers == ()


async def test_router_registry_frozen_after_register() -> None:
    """The registry freezes with the rest: late ``add`` calls fail loudly."""
    result = await register_modules({"core": stub_entry("core")})

    assert result.router_registry.frozen
    with pytest.raises(RouterRegistryError):
        result.router_registry.register(APIRouter(), module="core")
    with pytest.raises(RouterRegistryError):
        result.router_registry.register(APIRouter(), module="core", prefix="/late")


def test_duplicate_prefix_rejected() -> None:
    """One prefix per module: the second registration raises."""
    registry = RouterRegistry()
    registry.register(APIRouter(), module="test", prefix="/reports")

    with pytest.raises(DuplicateRouterPrefixError):
        registry.register(APIRouter(), module="test", prefix="/reports")


def test_duplicate_default_prefix_rejected() -> None:
    """Two bare ``add(router)`` calls collide on the module root."""
    registry = RouterRegistry()
    registry.register(APIRouter(), module="test")

    with pytest.raises(DuplicateRouterPrefixError):
        registry.register(APIRouter(), module="test")


def test_same_prefix_across_modules_allowed() -> None:
    """Attribution is per module: ``core`` and ``test`` may share a prefix."""
    registry = RouterRegistry()
    registry.register(APIRouter(), module="core", prefix="/reports")
    registry.register(APIRouter(), module="test", prefix="/reports")

    registry.freeze(module_order=("core", "test"), dependencies={})

    assert [reg.module for reg in registry.ordered()] == ["core", "test"]


@pytest.mark.parametrize("prefix", ["reports", "/reports/", "reports/"])
def test_bad_prefix_rejected(prefix: str) -> None:
    """Prefixes are ``""`` or ``/``-led with no trailing slash."""
    with pytest.raises(RouterRegistryError):
        RouterRegistry().register(APIRouter(), module="test", prefix=prefix)


def test_freeze_rejects_unknown_module() -> None:
    """Registrations attributed outside the resolved order fail at freeze."""
    registry = RouterRegistry()
    registry.register(APIRouter(), module="ghost")

    with pytest.raises(RouterRegistryError):
        registry.freeze(module_order=("core",), dependencies={})


async def test_router_tags_kept_for_openapi() -> None:
    """Tags ride along so the tenant document can label module operations."""
    router = APIRouter()

    def _add(ctx: RegistrationContext) -> None:
        ctx.routers.add(router, tags=("reports",))

    result = await register_modules({"test": stub_entry("test", register=_add)})

    assert result.routers[0].tags == ("reports",)
    assert result.routers[0].router is router


def test_manifest_without_routers_field_still_loads() -> None:
    """Older ``module.yaml`` files without ``routers:`` keep working."""
    manifest = ModuleManifest(name="test", version="0.1.0")
    assert manifest.name == "test"
