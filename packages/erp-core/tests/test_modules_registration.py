"""Registration phase: ordered register, facade wiring, freeze, hook ordering."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from uuid import UUID, uuid4

import pytest
from erp_core.controllers import Controller, ControllerRegistry, ControllerRegistryError
from erp_core.hooks import HookDependencyError, HookRegistry, HookRegistryError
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


async def sample_hook(doc: object, ctx: object) -> None:
    return None


async def sales_hook(doc: object, ctx: object) -> None:
    return None


async def discounts_hook(doc: object, ctx: object) -> None:
    return None


async def sample_job() -> None:
    return None


async def test_hooks_register_on_registry_with_module_attribution() -> None:
    def register(ctx: RegistrationContext) -> None:
        ctx.hooks.register("sales.Order", "validate", sample_hook)

    result = await register_modules({"sales": stub_entry("sales", register=register)})

    assert isinstance(result.hooks, HookRegistry)
    assert result.hooks.hooks_for("sales.Order", "validate") == [sample_hook]


async def test_hooks_end_up_in_dependency_order() -> None:
    def register_sales(ctx: RegistrationContext) -> None:
        ctx.hooks.register("sales.Order", "validate", sales_hook)

    def register_discounts(ctx: RegistrationContext) -> None:
        ctx.hooks.register("sales.Order", "validate", discounts_hook)

    result = await register_modules(
        {
            # Entry insertion is discounts-first: module order still wins.
            "discounts": stub_entry("discounts", ("sales",), register_discounts),
            "sales": stub_entry("sales", register=register_sales),
        }
    )

    assert result.order == ("sales", "discounts")
    assert result.hooks.hooks_for("sales.Order", "validate") == [sales_hook, discounts_hook]


async def test_hooks_priority_beats_module_order() -> None:
    def register_sales(ctx: RegistrationContext) -> None:
        ctx.hooks.register("sales.Order", "validate", sales_hook, priority=100)

    def register_discounts(ctx: RegistrationContext) -> None:
        ctx.hooks.register("sales.Order", "validate", discounts_hook, priority=5)

    result = await register_modules(
        {
            "discounts": stub_entry("discounts", ("sales",), register_discounts),
            "sales": stub_entry("sales", register=register_sales),
        }
    )

    assert result.hooks.hooks_for("sales.Order", "validate") == [discounts_hook, sales_hook]


async def test_explicit_hook_registry_is_used_and_frozen() -> None:
    def register(ctx: RegistrationContext) -> None:
        ctx.hooks.register("sales.Order", "validate", sample_hook)

    hooks = HookRegistry()
    result = await register_modules(
        {"sales": stub_entry("sales", register=register)}, hook_registry=hooks
    )

    assert result.hooks is hooks
    assert hooks.hooks_for("sales.Order", "validate") == [sample_hook]
    with pytest.raises(HookRegistryError, match="frozen"):
        hooks.register("sales.Order", "validate", sample_hook, module="sales")


async def test_hook_without_owner_dependency_fails_at_freeze() -> None:
    def register(ctx: RegistrationContext) -> None:
        ctx.hooks.register("sales.Order", "validate", sample_hook)

    # Freeze errors propagate unwrapped; the registry error names the module.
    with pytest.raises(HookDependencyError, match="rogue"):
        await register_modules({"rogue": stub_entry("rogue", register=register)})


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
    connection: object | None = None


async def test_lifecycle_hooks_default_to_noop() -> None:
    tenant: TenantContext = StubTenant(tenant_id=uuid4())
    module = stub_entry("core").module

    await module.on_install(tenant)
    await module.on_upgrade(tenant, "0.9.0")

    result = await register_modules({"core": stub_entry("core")})
    assert isinstance(result, RegistrationResult)
    assert result.manifests["core"].name == "core"
    assert result.dependencies == {"core": ()}
