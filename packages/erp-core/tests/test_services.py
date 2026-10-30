from decimal import Decimal
from typing import Protocol, runtime_checkable

import pytest
from erp_core.services import (
    DuplicateServiceError,
    IncompatibleServiceError,
    RegistryFrozenError,
    RegistryNotFrozenError,
    ServiceDependencyError,
    ServiceRegistry,
    UnknownServiceError,
)


@runtime_checkable
class Pricing(Protocol):
    async def price_for(self, *, customer_id: str, item_id: str) -> Decimal: ...


class DefaultPricing:
    async def price_for(self, *, customer_id: str, item_id: str) -> Decimal:
        return Decimal("10.0")


class ContractPricing(DefaultPricing):
    async def price_for(self, *, customer_id: str, item_id: str) -> Decimal:
        return Decimal("8.0")


class MissingMethodPricing:
    async def quote(self, *, customer_id: str) -> Decimal:
        return Decimal("1.0")


class RenamedParamPricing:
    async def price_for(self, *, customer: str, item_id: str) -> Decimal:
        return Decimal("8.0")


class SyncPricing:
    def price_for(self, *, customer_id: str, item_id: str) -> Decimal:
        return Decimal("8.0")


class ExtraDefaultPricing:
    async def price_for(self, *, customer_id: str, item_id: str, currency: str = "USD") -> Decimal:
        return Decimal("8.0")


def make_registry() -> ServiceRegistry:
    return ServiceRegistry(
        module_dependencies={
            "sales": set(),
            "contracts": {"sales"},
            "loyalty": {"contracts"},
            "unrelated": set(),
        }
    )


def test_provide_freeze_get_returns_impl() -> None:
    registry = make_registry()
    registry.provide("sales.pricing", DefaultPricing, module="sales")

    registry.freeze()

    assert registry.get("sales.pricing") is DefaultPricing


def test_get_before_freeze_raises() -> None:
    registry = make_registry()
    registry.provide("sales.pricing", DefaultPricing, module="sales")

    with pytest.raises(RegistryNotFrozenError, match=r"sales\.pricing"):
        registry.get("sales.pricing")


def test_get_unknown_service_raises_after_freeze() -> None:
    registry = make_registry()
    registry.freeze()

    with pytest.raises(UnknownServiceError, match=r"billing\.tax"):
        registry.get("billing.tax")


def test_double_provide_fails_at_freeze() -> None:
    registry = make_registry()
    registry.provide("sales.pricing", DefaultPricing, module="sales")
    registry.provide("sales.pricing", DefaultPricing, module="contracts")

    with pytest.raises(DuplicateServiceError, match="provided twice"):
        registry.freeze()


def test_override_unknown_service_fails_at_freeze() -> None:
    registry = make_registry()
    registry.override("billing.tax", DefaultPricing, module="contracts")

    with pytest.raises(UnknownServiceError, match=r"billing\.tax"):
        registry.freeze()


def test_override_without_dependency_fails_at_freeze() -> None:
    registry = make_registry()
    registry.provide("sales.pricing", DefaultPricing, module="sales")
    registry.override("sales.pricing", ContractPricing, module="unrelated")

    with pytest.raises(ServiceDependencyError, match="does not declare a dependency"):
        registry.freeze()


def test_override_with_dependency_succeeds() -> None:
    registry = make_registry()
    registry.provide("sales.pricing", DefaultPricing, module="sales")
    registry.override("sales.pricing", ContractPricing, module="contracts")

    registry.freeze()

    assert registry.get("sales.pricing") is ContractPricing


def test_incompatible_override_missing_method_fails_at_freeze() -> None:
    registry = make_registry()
    registry.provide("sales.pricing", DefaultPricing, module="sales")
    registry.override("sales.pricing", MissingMethodPricing, module="contracts")

    with pytest.raises(IncompatibleServiceError, match="price_for"):
        registry.freeze()


def test_incompatible_override_renamed_param_fails_at_freeze() -> None:
    registry = make_registry()
    registry.provide("sales.pricing", DefaultPricing, module="sales")
    registry.override("sales.pricing", RenamedParamPricing, module="contracts")

    with pytest.raises(IncompatibleServiceError, match="customer_id"):
        registry.freeze()


def test_incompatible_override_sync_replacing_async_fails_at_freeze() -> None:
    registry = make_registry()
    registry.provide("sales.pricing", DefaultPricing, module="sales")
    registry.override("sales.pricing", SyncPricing, module="contracts")

    with pytest.raises(IncompatibleServiceError, match="must be async"):
        registry.freeze()


def test_override_with_extra_defaulted_param_is_compatible() -> None:
    registry = make_registry()
    registry.provide("sales.pricing", DefaultPricing, module="sales")
    registry.override("sales.pricing", ExtraDefaultPricing, module="contracts")

    registry.freeze()

    assert registry.get("sales.pricing") is ExtraDefaultPricing


def test_override_chain_last_wins_and_history_recorded() -> None:
    registry = make_registry()
    registry.provide("sales.pricing", DefaultPricing, module="sales")
    registry.override("sales.pricing", ContractPricing, module="contracts")
    registry.override("sales.pricing", ExtraDefaultPricing, module="loyalty")

    registry.freeze()

    assert registry.get("sales.pricing") is ExtraDefaultPricing
    assert registry.history("sales.pricing") == ("sales", "contracts", "loyalty")


def test_override_chain_may_depend_on_original_provider() -> None:
    registry = ServiceRegistry(
        module_dependencies={"sales": set(), "vip": {"sales"}, "vip2": {"sales"}}
    )
    registry.provide("sales.pricing", DefaultPricing, module="sales")
    registry.override("sales.pricing", ContractPricing, module="vip")
    registry.override("sales.pricing", ExtraDefaultPricing, module="vip2")

    registry.freeze()

    assert registry.get("sales.pricing") is ExtraDefaultPricing


def test_typed_get_returns_protocol_type() -> None:
    registry = make_registry()
    registry.provide("sales.pricing", DefaultPricing, module="sales")
    registry.override("sales.pricing", ContractPricing, module="contracts")
    registry.freeze()

    pricing: Pricing = registry.get("sales.pricing", Pricing)  # type: ignore[type-abstract]  # Protocol checked at runtime by the registry

    assert isinstance(pricing, Pricing)


def test_typed_get_rejects_implementation_outside_protocol() -> None:
    registry = make_registry()
    registry.provide("sales.pricing", DefaultPricing, module="sales")
    registry.freeze()

    with pytest.raises(IncompatibleServiceError, match="MissingMethodProtocol"):
        registry.get("sales.pricing", MissingMethodProtocol)  # type: ignore[type-abstract]  # Protocol checked at runtime by the registry


@runtime_checkable
class MissingMethodProtocol(Protocol):
    async def never_implemented(self) -> None: ...


def test_explicit_protocol_enforced_at_freeze() -> None:
    registry = make_registry()
    registry.provide("sales.pricing", DefaultPricing, module="sales", protocol=Pricing)
    registry.override("sales.pricing", MissingMethodPricing, module="contracts")

    with pytest.raises(IncompatibleServiceError, match="price_for"):
        registry.freeze()


def test_provider_violating_declared_protocol_fails_at_freeze() -> None:
    registry = make_registry()
    registry.provide("sales.pricing", MissingMethodPricing, module="sales", protocol=Pricing)

    with pytest.raises(IncompatibleServiceError, match="does not satisfy"):
        registry.freeze()


def test_mutation_after_freeze_raises() -> None:
    registry = make_registry()
    registry.provide("sales.pricing", DefaultPricing, module="sales")
    registry.freeze()

    with pytest.raises(RegistryFrozenError, match="frozen"):
        registry.provide("sales.other", DefaultPricing, module="sales")
    with pytest.raises(RegistryFrozenError, match="frozen"):
        registry.override("sales.pricing", ContractPricing, module="contracts")
    with pytest.raises(RegistryFrozenError, match="frozen"):
        registry.register_module("late", depends={"sales"})


def test_freeze_is_idempotent() -> None:
    registry = make_registry()
    registry.provide("sales.pricing", DefaultPricing, module="sales")
    registry.freeze()
    registry.freeze()

    assert registry.get("sales.pricing") is DefaultPricing


def test_history_unknown_service_raises() -> None:
    registry = make_registry()
    registry.freeze()

    with pytest.raises(UnknownServiceError, match=r"billing\.tax"):
        registry.history("billing.tax")
