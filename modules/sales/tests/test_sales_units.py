"""Sales money-math and pricing-contract unit tests (issue #48).

Pure tests: no database needed. They pin the rounding rules, the
line/header math (exact sums of rounded lines), the guards, and the
replace mechanism of the ``sales.pricing`` service (provide then
override through a fresh registry, like every other service).
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest
from erp_core.services import ServiceRegistry
from erp_sales.controllers import QuotationController
from erp_sales.pricing import PRICING_SERVICE, DefaultPricingService
from erp_sales.totals import compute_totals, price_line, round_money


def test_round_money_rules() -> None:
    assert round_money(Decimal("2.5"), decimal_places=0) == Decimal(3)
    assert round_money(Decimal("2.5"), decimal_places=0, rounding="half_even") == Decimal(2)
    assert round_money(Decimal("3.5"), decimal_places=0, rounding="half_even") == Decimal(4)
    assert round_money(Decimal("2.51"), decimal_places=0, rounding="down") == Decimal(2)
    assert round_money(Decimal("2.51"), decimal_places=0, rounding="up") == Decimal(3)
    assert round_money(Decimal("10.333"), decimal_places=2) == Decimal("10.33")
    assert round_money(Decimal("10.335"), decimal_places=2) == Decimal("10.34")
    assert round_money(Decimal(7), decimal_places=3) == Decimal("7.000")


def test_round_money_rejects_float_and_bad_rules() -> None:
    with pytest.raises(ValueError):
        round_money(2.5)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        round_money(Decimal(1), decimal_places=7)
    with pytest.raises(ValueError):
        round_money(Decimal(1), rounding="bankers")


def test_price_line_math() -> None:
    priced = price_line({"qty": "3", "rate": "10", "discount_percent": "10", "tax_rate": "20"})
    assert priced.base == Decimal("30.00")
    assert priced.discount == Decimal("3.00")
    assert priced.tax == Decimal("5.40")
    assert priced.amount == Decimal("32.40")


def test_price_line_rounds_each_step() -> None:
    priced = price_line({"qty": "3", "rate": "10.333"})
    assert priced.base == Decimal("31.00")
    assert priced.amount == Decimal("31.00")


def test_price_line_guards() -> None:
    with pytest.raises(ValueError):
        price_line({"qty": "0", "rate": "10"})
    with pytest.raises(ValueError):
        price_line({"qty": "-2", "rate": "10"})
    with pytest.raises(ValueError):
        price_line({"qty": "2", "rate": "-10"})
    with pytest.raises(ValueError):
        price_line({"qty": "2"})
    with pytest.raises(ValueError):
        price_line({"qty": "2", "rate": "10", "discount_percent": "101"})
    with pytest.raises(ValueError):
        price_line({"qty": "2", "rate": "10", "tax_rate": "-1"})


def test_compute_totals_are_exact_sums_of_rounded_lines() -> None:
    totals = compute_totals(
        [
            {"qty": "3", "rate": "10.333"},
            {"qty": "1", "rate": "5", "discount_percent": "50", "tax_rate": "10"},
        ]
    )
    # Line 1: 31.00. Line 2: base 5.00, discount 2.50, tax 0.25, amount 2.75.
    assert totals.subtotal == Decimal("36.00")
    assert totals.discount_total == Decimal("2.50")
    assert totals.tax_total == Decimal("0.25")
    assert totals.grand_total == Decimal("33.75")


def test_controller_owns_the_totals_computation() -> None:
    controller = QuotationController({})
    totals = controller.compute_totals([{"qty": "2", "rate": "7.5", "tax_rate": "10"}])
    assert totals.subtotal == Decimal("15.00")
    assert totals.tax_total == Decimal("1.50")
    assert totals.grand_total == Decimal("16.50")


class _StubStore:
    """Minimal EntityStore stand-in: filters in-memory rows via the filter DSL."""

    def __init__(self, rows: list[dict[str, Any]], tenant_id: Any) -> None:
        self._rows = rows
        self._tenant_id = tenant_id
        self.calls: list[tuple[Any, Any]] = []

    async def find_one(
        self, where: Any = None, *, order_by: Any = None, include_deleted: bool = False
    ) -> dict[str, Any] | None:
        assert not include_deleted
        self.calls.append((where, order_by))
        # The store is tenant-bound: rows of other tenants never match,
        # and the caller never passes tenant_id in the filter.
        assert where is not None
        assert "tenant_id" not in str(where)
        clauses = where.get("and", []) if isinstance(where, dict) else []
        item: Any = None
        currency: Any = None
        on_date: Any = None
        for leaf in clauses:
            if not isinstance(leaf, dict):
                continue
            if leaf.get("field") == "item":
                item = leaf.get("value")
            elif leaf.get("field") == "currency_code":
                currency = leaf.get("value")
            elif leaf.get("or"):
                for branch in leaf["or"]:
                    if isinstance(branch, dict) and branch.get("op") in ("<=", ">="):
                        on_date = branch.get("value")
        assert item is not None
        assert currency is not None
        assert on_date is not None
        assert order_by == ["valid_from DESC NULLS LAST", "id DESC"]
        probe = date.fromisoformat(str(on_date)) if isinstance(on_date, str) else on_date
        candidates = [
            row
            for row in self._rows
            if row["tenant_id"] == self._tenant_id
            and str(row["item"]) == str(item)
            and row["currency_code"] == currency
            and (row["valid_from"] is None or row["valid_from"] <= probe)
            and (row["valid_until"] is None or row["valid_until"] >= probe)
        ]
        # ORDER BY valid_from DESC NULLS LAST, id DESC: nulls sort last.
        candidates.sort(
            key=lambda row: (row["valid_from"] is not None, row["valid_from"] or date.min),
            reverse=True,
        )
        return dict(candidates[0]) if candidates else None


async def test_default_pricing_picks_latest_covering_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import erp_sales.pricing as pricing_module

    tenant_id = uuid4()
    item = uuid4()
    service = DefaultPricingService()
    rows = [
        {
            "tenant_id": tenant_id,
            "item": item,
            "currency_code": "USD",
            "price": Decimal(10),
            "valid_from": None,
            "valid_until": None,
        },
        {
            "tenant_id": tenant_id,
            "item": item,
            "currency_code": "USD",
            "price": Decimal(12),
            "valid_from": date(2026, 1, 1),
            "valid_until": None,
        },
    ]
    stores: list[_StubStore] = []

    async def fake_for_entity(connection: Any, entity_key: str, *, tenant_id: Any) -> Any:
        assert entity_key == "sales.ItemPrice"
        assert tenant_id == rows[0]["tenant_id"]
        store = _StubStore(rows, tenant_id)
        stores.append(store)
        return store

    monkeypatch.setattr(pricing_module.EntityStore, "for_entity", fake_for_entity)
    connection = object()
    assert await service.price_for(
        connection,  # type: ignore[arg-type]
        tenant_id,
        item,
        uuid4(),
        Decimal(1),
        date(2025, 6, 1),
    ) == Decimal(10)
    assert await service.price_for(
        connection,  # type: ignore[arg-type]
        tenant_id,
        item,
        uuid4(),
        Decimal(1),
        date(2026, 6, 1),
    ) == Decimal(12)
    assert (
        await service.price_for(
            connection,  # type: ignore[arg-type]
            tenant_id,
            item,
            uuid4(),
            Decimal(1),
            date(2026, 6, 1),
            currency="EUR",
        )
        is None
    )


async def test_pricing_service_is_overridable_through_the_registry() -> None:
    """Provide then override ``sales.pricing``: the override wins when compatible."""

    class ContractPricing:
        async def price_for(
            self,
            connection: Any,
            tenant_id: Any,
            item: Any,
            customer: Any,
            quantity: Any,
            on_date: Any,
            *,
            currency: str = "USD",
        ) -> Decimal | None:
            _ = (connection, tenant_id, item, customer, quantity, on_date, currency)
            return Decimal(1)

    registry = ServiceRegistry()
    registry.register_module("sales", [])
    registry.register_module("contracts", ["sales"])
    registry.provide(PRICING_SERVICE, DefaultPricingService(), module="sales")
    registry.override(PRICING_SERVICE, ContractPricing(), module="contracts")
    registry.freeze()

    assert isinstance(registry.get(PRICING_SERVICE), ContractPricing)
    assert registry.history(PRICING_SERVICE) == ("sales", "contracts")


async def test_pricing_override_needs_a_dependency() -> None:
    """An override without a declared dependency on the provider fails at freeze."""
    from erp_core.services import ServiceDependencyError

    registry = ServiceRegistry()
    registry.register_module("sales", [])
    registry.register_module("stranger", [])
    registry.provide(PRICING_SERVICE, DefaultPricingService(), module="sales")

    class OtherPricing(DefaultPricingService):
        pass

    registry.override(PRICING_SERVICE, OtherPricing(), module="stranger")
    with pytest.raises(ServiceDependencyError):
        registry.freeze()


@pytest.fixture
def empty_services() -> Iterator[None]:
    """A frozen registry with no provider: masterdata and printing absent from the build."""
    from erp_core.services import get_service_registry, set_service_registry

    registry = ServiceRegistry()
    registry.freeze()
    previous = get_service_registry()
    set_service_registry(registry)
    try:
        yield
    finally:
        set_service_registry(previous)


class _AllFeatures:
    async def available(self, feature: str) -> bool:
        del feature
        return True


class _NoQueries:
    def __getattr__(self, name: str) -> object:
        raise AssertionError(f"unexpected database call: {name}")


async def test_rounding_degrades_to_two_places_without_the_currency_provider(
    empty_services: None,
) -> None:
    """Issue #348: ``masterdata.currency`` absent means plain 2-decimal half-up."""
    from erp_sales.documents import currency_rounding

    connection: Any = _NoQueries()
    assert await currency_rounding(connection, uuid4(), _AllFeatures(), "JPY") == (2, "half_up")
    assert await currency_rounding(connection, uuid4(), None, "JPY") == (2, "half_up")


async def test_print_formats_skip_without_the_printing_provider(empty_services: None) -> None:
    from erp_sales.fixtures import ensure_default_sales_formats

    class _PrintingEnabled:
        async def fetchval(self, *args: object) -> str:
            del args
            return "enabled"

    connection: Any = _PrintingEnabled()
    assert await ensure_default_sales_formats(connection, tenant_id=uuid4()) == []
