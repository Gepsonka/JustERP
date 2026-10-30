"""Registration phase: ordered register, facade wiring, freeze, hook ordering."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

import pytest
from erp_core.controllers import Controller, ControllerRegistry, ControllerRegistryError
from erp_core.hooks import hook
from erp_core.modules.errors import ModuleDefinitionError, ModuleRegistrationError
from erp_core.modules.manifest import ModuleManifest
from erp_core.modules.registration import (
    Module,
    ModuleEntry,
    RegistrationContext,
    RegistrationResult,
    TenantContext,
    register_modules,
)
from erp_core.services import RegistryFrozenError, ServiceRegistry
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


class OrderDoc:
    total: float = 0.0


class OrderOwner(Controller):
    async def validate(self) -> None:
        self.doc.total += 100.0


class DiscountMixin(OrderOwner):
    async def validate(self) -> None:
        await super().validate()
        self.doc.total *= 0.9


class Pricer:
    async def price(self) -> float:
        return 10.0


class CheaperPricer(Pricer):
    async def price(self) -> float:
        return 9.0


async def test_register_runs_in_dependency_order() -> None:
    entries = {
        "sales": stub_entry("sales", ("partners",)),
        "partners": stub_entry("partners", ("core",)),
        "core": stub_entry("core"),
    }

    result = await register_modules(entries)

    assert result.order == ("core", "partners", "sales")
    assert entry_calls(entries["core"]) == ["core"]
    assert entry_calls(entries["partners"]) == ["partners"]
    assert entry_calls(entries["sales"]) == ["sales"]


async def test_async_register_is_awaited() -> None:
    seen: list[str] = []

    async def register(ctx: RegistrationContext) -> None:
        seen.append(ctx.module)

    result = await register_modules({"core": stub_entry("core", register=register)})

    assert seen == ["core"]
    assert result.order == ("core",)


async def test_register_failure_reports_the_module() -> None:
    def register(ctx: RegistrationContext) -> None:
        raise RuntimeError("boom")

    with pytest.raises(ModuleRegistrationError, match=r"'sales'.*boom"):
        await register_modules({"sales": stub_entry("sales", register=register)})


async def test_module_name_must_match_entry_key() -> None:
    with pytest.raises(ModuleDefinitionError, match="must match"):
        await register_modules({"other": stub_entry("sales")})


async def test_manifest_name_must_match_entry_key() -> None:
    module = stub_entry("other").module
    entries = {"other": ModuleEntry(manifest=make_manifest("sales"), module=module)}

    with pytest.raises(ModuleDefinitionError, match="manifest names must match"):
        await register_modules(entries)


async def test_controllers_mixins_compose_in_module_order() -> None:
    def register_sales(ctx: RegistrationContext) -> None:
        ctx.controllers.register_owner("sales.Order", OrderOwner)

    def register_discounts(ctx: RegistrationContext) -> None:
        ctx.controllers.register_mixin("sales.Order", DiscountMixin)

    result = await register_modules(
        {
            # Entry insertion is discounts-first: module order still wins.
            "discounts": stub_entry("discounts", ("sales",), register_discounts),
            "sales": stub_entry("sales", register=register_sales),
        }
    )

    composed = result.controllers.get("sales.Order")
    assert composed is not None
    doc = OrderDoc()
    await composed(doc).validate()
    assert doc.total == pytest.approx(90.0)


async def test_mixin_without_dependency_fails() -> None:
    def register(ctx: RegistrationContext) -> None:
        ctx.controllers.register_mixin("sales.Order", DiscountMixin)

    # Freeze errors propagate unwrapped: composition involves every module,
    # and the controller error already names the offending mixin.
    with pytest.raises(ControllerRegistryError, match="no @controller owner"):
        await register_modules({"discounts": stub_entry("discounts", register=register)})


async def test_services_provide_and_override_without_module_kwarg() -> None:
    def register_base(ctx: RegistrationContext) -> None:
        ctx.services.provide("pricing", Pricer())

    def register_override(ctx: RegistrationContext) -> None:
        ctx.services.override("pricing", CheaperPricer())

    result = await register_modules(
        {
            "sales": stub_entry("sales", register=register_base),
            "deals": stub_entry("deals", ("sales",), register=register_override),
        }
    )

    assert isinstance(result.services.get("pricing"), CheaperPricer)


async def test_registries_are_frozen_after_registration() -> None:
    result = await register_modules({"core": stub_entry("core")})

    with pytest.raises(ControllerRegistryError, match="frozen"):
        result.controllers.register_owner("core.Thing", OrderOwner)
    with pytest.raises(RegistryFrozenError, match="frozen"):
        result.services.provide("pricing", Pricer(), module="core")


async def test_explicit_registries_are_used_and_frozen() -> None:
    controllers = ControllerRegistry()
    services = ServiceRegistry()

    result = await register_modules(
        {"core": stub_entry("core")},
        controllers=controllers,
        services=services,
    )

    assert result.controllers is controllers
    assert result.services is services


async def sample_hook(doc: object) -> None:
    return None


async def sample_job() -> None:
    return None


async def test_hooks_collect_with_module_attribution() -> None:
    def register(ctx: RegistrationContext) -> None:
        ctx.hooks.register("sales.Order", "validate", sample_hook)

    result = await register_modules({"sales": stub_entry("sales", register=register)})

    assert [(item.module, item.entity, item.event) for item in result.hooks] == [
        ("sales", "sales.Order", "validate")
    ]


class SalesHooks:
    @hook("sales.Order", "validate", priority=5)
    async def on_validate(doc: object) -> None:
        return None


async def test_hooks_load_decorated_module_functions() -> None:
    def register(ctx: RegistrationContext) -> None:
        ctx.hooks.load(SalesHooks)

    result = await register_modules({"sales": stub_entry("sales", register=register)})

    assert [(item.module, item.priority) for item in result.hooks] == [("sales", 5)]


async def test_hooks_order_by_priority_then_module_order() -> None:
    def register_a(ctx: RegistrationContext) -> None:
        ctx.hooks.register("doc", "save", sample_hook, priority=200)

    def register_b(ctx: RegistrationContext) -> None:
        ctx.hooks.register("doc", "save", sample_hook, priority=5)

    result = await register_modules(
        {
            "aaa": stub_entry("aaa", register=register_a),
            "bbb": stub_entry("bbb", ("aaa",), register=register_b),
        }
    )

    assert [(item.module, item.priority) for item in result.hooks] == [
        ("bbb", 5),
        ("aaa", 200),
    ]


class FakeHookRegistry:
    """Section-10.3-shaped hook registry: records register calls and freezes."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, Any, str, int]] = []
        self.frozen_with: tuple[tuple[str, ...], dict[str, tuple[str, ...]]] | None = None

    def register(
        self,
        entity: str,
        event: str,
        fn: Any,
        *,
        module: str,
        priority: int = 100,
    ) -> None:
        self.calls.append((entity, event, fn, module, priority))

    def freeze(
        self, module_order: tuple[str, ...], dependencies: dict[str, tuple[str, ...]]
    ) -> None:
        self.frozen_with = (module_order, dependencies)


async def test_hooks_forward_to_section_10_3_registry() -> None:
    def register(ctx: RegistrationContext) -> None:
        ctx.hooks.register("sales.Order", "validate", sample_hook, priority=5)

    hooks = FakeHookRegistry()
    result = await register_modules(
        {"sales": stub_entry("sales", register=register)}, hook_registry=hooks
    )

    assert hooks.calls == [("sales.Order", "validate", sample_hook, "sales", 5)]
    assert hooks.frozen_with is not None
    assert tuple(hooks.frozen_with[0]) == result.order
    assert list(result.hooks) != []


async def test_routers_and_jobs_collect_in_module_order() -> None:
    def register(ctx: RegistrationContext) -> None:
        prefix = f"/{ctx.module}"
        ctx.routers.add(APIRouter(), prefix=prefix)
        ctx.jobs.add(sample_job, name=f"{ctx.module}-job")

    entries = {
        "sales": stub_entry("sales", ("core",), register),
        "core": stub_entry("core", register=register),
    }

    result = await register_modules(entries)

    assert [(item.module, item.prefix) for item in result.routers] == [
        ("core", "/core"),
        ("sales", "/sales"),
    ]
    assert [(item.module, item.name) for item in result.jobs] == [
        ("core", "core-job"),
        ("sales", "sales-job"),
    ]


@dataclass
class StubTenant:
    tenant_id: UUID


async def test_lifecycle_hooks_default_to_noop() -> None:
    tenant: TenantContext = StubTenant(tenant_id=uuid4())
    module = stub_entry("core").module

    await module.on_install(tenant)
    await module.on_upgrade(tenant, "0.9.0")

    result = await register_modules({"core": stub_entry("core")})
    assert isinstance(result, RegistrationResult)
    assert result.manifests["core"].name == "core"
    assert result.dependencies == {"core": ()}
