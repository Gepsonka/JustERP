"""Controller registry: MRO composition, ordering, startup errors, async chains.

Mixins subclass the owner here only so static type checking sees the
``super()`` chain and ``self.doc``; at runtime plain mixins (no base
class, as in ARCHITECTURE.md section 10.4) compose identically, which
``test_plain_mixin_without_owner_base_composes`` proves.
"""

from __future__ import annotations

import warnings
from dataclasses import dataclass, field
from decimal import Decimal

import pytest
from erp_core.controllers import (
    Controller,
    ControllerDependencyError,
    ControllerMixinWarning,
    ControllerRegistry,
    ControllerRegistryError,
    DuplicateOwnerError,
    MissingOwnerError,
    build_controller,
    controller,
    extends,
)


@dataclass
class OrderDoc:
    """Minimal stand-in for an engine document in registry tests."""

    lines_total: Decimal = Decimal("100")
    discount_pct: Decimal = Decimal("10")
    grand_total: Decimal = Decimal("0")
    log: list[str] = field(default_factory=list)
    status: str = "Draft"


class SalesOrderOwner(Controller):
    """Owner of sales.SalesOrder in tests: the leaf of every super() chain."""

    def compute_totals(self) -> None:
        self.doc.log.append("owner")
        self.doc.grand_total = self.doc.lines_total


class DiscountMixin(SalesOrderOwner):
    """Discounts module mixin: wraps the owner's computation via super()."""

    def compute_totals(self) -> None:
        self.doc.log.append("discount-before")
        super().compute_totals()
        if self.doc.discount_pct:
            self.doc.grand_total = self.doc.grand_total * (
                1 - self.doc.discount_pct / Decimal("100")
            )
        self.doc.log.append("discount-after")


class LoyaltyMixin(SalesOrderOwner):
    """Loyalty module mixin: most dependent, wraps everything below it."""

    def compute_totals(self) -> None:
        self.doc.log.append("loyalty-before")
        super().compute_totals()
        self.doc.log.append("loyalty-after")


def test_module_overrides_computation_in_another_module() -> None:
    """Acceptance: a module overrides another module's controller computation."""
    registry = ControllerRegistry()
    registry.register_owner("sales.SalesOrder", SalesOrderOwner, module="sales")
    registry.register_mixin("sales.SalesOrder", DiscountMixin, module="discounts")

    composed = registry.build(
        "sales.SalesOrder",
        module_order=["sales", "discounts"],
        dependencies={"discounts": ["sales"]},
    )

    doc = OrderDoc()
    composed(doc).compute_totals()
    assert doc.grand_total == Decimal("90")
    assert doc.log == ["discount-before", "owner", "discount-after"]


def test_three_module_super_chain_runs_last_loaded_first() -> None:
    """Last-loaded mixin wraps everything: loyalty -> discounts -> owner."""
    registry = ControllerRegistry()
    registry.register_owner("sales.SalesOrder", SalesOrderOwner, module="sales")
    # Registered out of dependency order on purpose: ordering must follow
    # module_order, not registration order.
    registry.register_mixin("sales.SalesOrder", LoyaltyMixin, module="loyalty")
    registry.register_mixin("sales.SalesOrder", DiscountMixin, module="discounts")

    composed = registry.build(
        "sales.SalesOrder",
        module_order=["sales", "discounts", "loyalty"],
        dependencies={"discounts": ["sales"], "loyalty": ["sales", "discounts"]},
    )

    doc = OrderDoc(discount_pct=Decimal("0"))
    composed(doc).compute_totals()
    assert doc.log == [
        "loyalty-before",
        "discount-before",
        "owner",
        "discount-after",
        "loyalty-after",
    ]
    assert doc.grand_total == Decimal("100")


def test_mixin_order_follows_module_order_not_registration_order() -> None:
    """Swapping module_order swaps which mixin wraps the other."""

    def build_chain(order: list[str]) -> list[str]:
        registry = ControllerRegistry()
        registry.register_owner("sales.SalesOrder", SalesOrderOwner, module="sales")
        registry.register_mixin("sales.SalesOrder", DiscountMixin, module="discounts")
        registry.register_mixin("sales.SalesOrder", LoyaltyMixin, module="loyalty")
        composed = registry.build(
            "sales.SalesOrder",
            module_order=order,
            dependencies={"discounts": ["sales"], "loyalty": ["sales"]},
        )
        doc = OrderDoc(discount_pct=Decimal("0"))
        composed(doc).compute_totals()
        return doc.log

    assert build_chain(["sales", "discounts", "loyalty"])[0] == "loyalty-before"
    assert build_chain(["sales", "loyalty", "discounts"])[0] == "discount-before"


async def test_async_lifecycle_chains_across_modules() -> None:
    """Async validate/on_submit chain across owner and two mixins."""

    class AuditedOrder(Controller):
        async def validate(self) -> None:
            await super().validate()
            self.doc.log.append("owner-validate")

        async def on_submit(self) -> None:
            await super().on_submit()
            self.doc.status = "To Deliver"

    class DiscountAudit(AuditedOrder):
        async def validate(self) -> None:
            self.doc.log.append("discount-before")
            await super().validate()
            self.doc.log.append("discount-after")

    class LoyaltyAudit(AuditedOrder):
        async def validate(self) -> None:
            self.doc.log.append("loyalty-before")
            await super().validate()
            self.doc.log.append("loyalty-after")

    registry = ControllerRegistry()
    registry.register_owner("sales.SalesOrder", AuditedOrder, module="sales")
    registry.register_mixin("sales.SalesOrder", DiscountAudit, module="discounts")
    registry.register_mixin("sales.SalesOrder", LoyaltyAudit, module="loyalty")
    composed = registry.build(
        "sales.SalesOrder",
        module_order=["sales", "discounts", "loyalty"],
        dependencies={"discounts": ["sales"], "loyalty": ["sales"]},
    )

    doc = OrderDoc()
    instance = composed(doc)
    await instance.validate()
    await instance.on_submit()

    assert doc.log == [
        "loyalty-before",
        "discount-before",
        "owner-validate",
        "discount-after",
        "loyalty-after",
    ]
    assert doc.status == "To Deliver"


def test_duplicate_owner_raises_at_build_time() -> None:
    """Two owners for one entity: registration is fine, build is the startup error."""
    registry = ControllerRegistry()
    registry.register_owner("sales.SalesOrder", SalesOrderOwner, module="sales")
    registry.register_owner("sales.SalesOrder", SalesOrderOwner, module="sales")

    with pytest.raises(DuplicateOwnerError, match="Duplicate controller owner"):
        registry.build("sales.SalesOrder", module_order=["sales"])


def test_mixin_without_owner_raises() -> None:
    registry = ControllerRegistry()
    registry.register_mixin("sales.SalesOrder", DiscountMixin, module="discounts")

    with pytest.raises(MissingOwnerError, match="no @controller owner is registered"):
        registry.build(
            "sales.SalesOrder",
            module_order=["sales", "discounts"],
            dependencies={"discounts": ["sales"]},
        )


def test_building_unknown_entity_raises_missing_owner() -> None:
    registry = ControllerRegistry()
    with pytest.raises(MissingOwnerError, match="no @controller owner is registered"):
        registry.build("sales.Missing", module_order=["sales"])


def test_mixin_without_declared_dependency_raises() -> None:
    registry = ControllerRegistry()
    registry.register_owner("sales.SalesOrder", SalesOrderOwner, module="sales")
    registry.register_mixin("sales.SalesOrder", DiscountMixin, module="rogue")

    with pytest.raises(ControllerDependencyError, match="does not declare a dependency"):
        registry.build(
            "sales.SalesOrder",
            module_order=["sales", "rogue"],
            dependencies={"rogue": ["test"]},
        )


def test_mixin_with_declared_dependency_builds() -> None:
    registry = ControllerRegistry()
    registry.register_owner("sales.SalesOrder", SalesOrderOwner, module="sales")
    registry.register_mixin("sales.SalesOrder", DiscountMixin, module="discounts")

    composed = registry.build(
        "sales.SalesOrder",
        module_order=["sales", "discounts"],
        dependencies={"sales": [], "discounts": ["sales"]},
    )
    assert issubclass(composed, SalesOrderOwner)


def test_same_module_mixin_needs_no_declared_dependency() -> None:
    """A module extending its own controller declares nothing extra."""

    class OwnMixin(SalesOrderOwner):
        pass

    registry = ControllerRegistry()
    registry.register_owner("sales.SalesOrder", SalesOrderOwner, module="sales")
    registry.register_mixin("sales.SalesOrder", OwnMixin, module="sales")

    composed = registry.build(
        "sales.SalesOrder",
        module_order=["sales"],
        dependencies={"sales": []},
    )
    assert issubclass(composed, SalesOrderOwner)


def test_transitive_dependency_satisfies_check() -> None:
    """loyalty -> discounts -> sales may extend sales controllers."""
    registry = ControllerRegistry()
    registry.register_owner("sales.SalesOrder", SalesOrderOwner, module="sales")
    registry.register_mixin("sales.SalesOrder", LoyaltyMixin, module="loyalty")

    composed = registry.build(
        "sales.SalesOrder",
        module_order=["sales", "discounts", "loyalty"],
        dependencies={"discounts": ["sales"], "loyalty": ["discounts"]},
    )
    assert issubclass(composed, SalesOrderOwner)


def test_skipped_dependency_check_when_not_provided() -> None:
    """Without declared dependencies the registry only orders, never rejects."""
    registry = ControllerRegistry()
    registry.register_owner("sales.SalesOrder", SalesOrderOwner, module="sales")
    registry.register_mixin("sales.SalesOrder", DiscountMixin, module="discounts")

    composed = registry.build("sales.SalesOrder", module_order=["sales", "discounts"])
    assert issubclass(composed, DiscountMixin)


def test_typo_like_mixin_method_warns_but_still_builds() -> None:
    """A mixin method resembling an owner method warns (never raises)."""

    class TypoMixin(SalesOrderOwner):
        def comput_totals(self) -> None:  # typo of compute_totals
            super().compute_totals()

    registry = ControllerRegistry()
    registry.register_owner("sales.SalesOrder", SalesOrderOwner, module="sales")
    registry.register_mixin("sales.SalesOrder", TypoMixin, module="discounts")

    with pytest.warns(ControllerMixinWarning, match="Did you mean 'compute_totals'"):
        composed = registry.build(
            "sales.SalesOrder",
            module_order=["sales", "discounts"],
            dependencies={"discounts": ["sales"]},
        )
    assert issubclass(composed, SalesOrderOwner)


def test_mixin_adding_new_method_does_not_warn() -> None:
    """Genuinely new mixin methods (and private helpers) stay silent."""

    class HelpfulMixin(SalesOrderOwner):
        def award_points(self) -> int:
            return self._points_for(self.doc.grand_total)

        def _points_for(self, total: Decimal) -> int:
            return int(total // Decimal("100"))

    registry = ControllerRegistry()
    registry.register_owner("sales.SalesOrder", SalesOrderOwner, module="sales")
    registry.register_mixin("sales.SalesOrder", HelpfulMixin, module="discounts")

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        composed = registry.build(
            "sales.SalesOrder",
            module_order=["sales", "discounts"],
            dependencies={"discounts": ["sales"]},
        )
    assert composed(OrderDoc()).award_points() == 0


def test_mixin_without_recorded_module_raises_clear_error() -> None:
    registry = ControllerRegistry()
    registry.register_owner("sales.SalesOrder", SalesOrderOwner, module="sales")
    registry.register_mixin("sales.SalesOrder", DiscountMixin)

    with pytest.raises(ControllerRegistryError, match="no module recorded"):
        registry.build("sales.SalesOrder", module_order=["sales", "discounts"])


def test_mixin_module_missing_from_module_order_raises() -> None:
    registry = ControllerRegistry()
    registry.register_owner("sales.SalesOrder", SalesOrderOwner, module="sales")
    registry.register_mixin("sales.SalesOrder", DiscountMixin, module="discounts")

    with pytest.raises(ControllerRegistryError, match="not in module_order"):
        registry.build("sales.SalesOrder", module_order=["sales"])


def test_duplicate_module_order_raises() -> None:
    registry = ControllerRegistry()
    registry.register_owner("sales.SalesOrder", SalesOrderOwner, module="sales")

    with pytest.raises(ControllerRegistryError, match="duplicates"):
        registry.build("sales.SalesOrder", module_order=["sales", "sales"])


def test_freeze_builds_everything_and_locks_registration() -> None:
    class CustomerOwner(Controller):
        pass

    registry = ControllerRegistry()
    registry.register_owner("sales.SalesOrder", SalesOrderOwner, module="sales")
    registry.register_mixin("sales.SalesOrder", DiscountMixin, module="discounts")
    registry.register_owner("test.Widget", CustomerOwner, module="test")

    controllers = registry.freeze(
        module_order=["test", "sales", "discounts"],
        dependencies={"discounts": ["sales"]},
    )

    assert set(controllers) == {"sales.SalesOrder", "test.Widget"}
    assert issubclass(controllers["sales.SalesOrder"], DiscountMixin)
    assert registry.get("sales.SalesOrder") is controllers["sales.SalesOrder"]
    assert registry.get("unknown.Thing") is None

    with pytest.raises(ControllerRegistryError, match="frozen"):
        registry.register_owner("test.Widget", CustomerOwner, module="test")
    with pytest.raises(ControllerRegistryError, match="frozen"):
        registry.register_mixin("test.Widget", DiscountMixin, module="discounts")


def test_registries_are_isolated() -> None:
    """Two registries composing the same entity do not share state."""

    class OtherOwner(Controller):
        def compute_totals(self) -> None:
            self.doc.grand_total = Decimal("7")

    first = ControllerRegistry()
    first.register_owner("sales.SalesOrder", SalesOrderOwner, module="sales")
    second = ControllerRegistry()
    second.register_owner("sales.SalesOrder", OtherOwner, module="sales")

    first_doc, second_doc = OrderDoc(), OrderDoc()
    first.build("sales.SalesOrder", module_order=["sales"])(first_doc).compute_totals()
    second.build("sales.SalesOrder", module_order=["sales"])(second_doc).compute_totals()
    assert first_doc.grand_total == Decimal("100")
    assert second_doc.grand_total == Decimal("7")


def test_global_decorators_compose_by_dependency_order() -> None:
    """@controller/@extends register globally; build_controller composes them."""

    @controller("glob21.SalesOrder", module="glob21")
    class GlobOwner(Controller):
        def compute_totals(self) -> None:
            self.doc.grand_total = Decimal("100")

    @extends("glob21.SalesOrder", module="glob21x")
    class GlobMixin(GlobOwner):
        def compute_totals(self) -> None:
            super().compute_totals()
            self.doc.grand_total = self.doc.grand_total * 2

    composed = build_controller(
        "glob21.SalesOrder",
        module_order=["glob21", "glob21x"],
        dependencies={"glob21x": ["glob21"]},
    )
    doc = OrderDoc()
    composed(doc).compute_totals()
    assert doc.grand_total == Decimal("200")


def test_plain_mixin_without_owner_base_composes() -> None:
    """ARCHITECTURE.md section 10.4 style: plain mixins chain through the MRO."""

    class PlainOwner(Controller):
        def compute_totals(self) -> None:
            self.doc.grand_total = self.doc.lines_total

    class PlainDiscount:
        def compute_totals(self) -> None:
            super().compute_totals()  # type: ignore[misc]  # provided by composed MRO
            self.doc.grand_total = self.doc.grand_total - Decimal("10")  # type: ignore[attr-defined]  # provided by composed MRO

    registry = ControllerRegistry()
    registry.register_owner("sales.SalesOrder", PlainOwner, module="sales")
    registry.register_mixin("sales.SalesOrder", PlainDiscount, module="discounts")

    composed = registry.build(
        "sales.SalesOrder",
        module_order=["sales", "discounts"],
        dependencies={"discounts": ["sales"]},
    )
    doc = OrderDoc()
    composed(doc).compute_totals()
    assert doc.grand_total == Decimal("90")
