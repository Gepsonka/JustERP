"""Pure invoice-money tests (issue #60).

The line/tax/total math and the base-currency allocation are pure
functions, so they are tested without a database: rounding follows the
invoice currency's own places (JPY 0, KWD 3, USD 2), the totals are the
sums of the rounded lines, and the ledger allocation always adds up to
the voucher total in whole cents.
"""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from erp_invoicing.money import allocate_cents, compute_totals, round_money


def test_totals_price_lines_and_tax_in_currency_places() -> None:
    totals = compute_totals(
        [
            {"qty": "2", "rate": "100", "tax_rate": "10"},
            {"qty": "1", "rate": Decimal("49.5"), "tax_rate": "0"},
        ],
        places=2,
    )
    assert totals.line_amounts == (Decimal("200.00"), Decimal("49.50"))
    assert totals.subtotal == Decimal("249.50")
    assert totals.tax_total == Decimal("20.00")
    assert totals.grand_total == Decimal("269.50")


def test_jpy_rounds_to_whole_yen_and_kwd_keeps_three_places() -> None:
    jpy = compute_totals(
        [{"qty": "3", "rate": "333.33", "tax_rate": "10"}], places=0, rounding="half_up"
    )
    assert jpy.line_amounts == (Decimal(1000),)
    assert jpy.tax_total == Decimal(100)
    assert jpy.grand_total == Decimal(1100)

    kwd = compute_totals(
        [{"qty": "1.234", "rate": "2.5", "tax_rate": "5"}], places=3, rounding="half_up"
    )
    assert kwd.line_amounts == (Decimal("3.085"),)
    assert kwd.tax_total == Decimal("0.154")
    assert kwd.grand_total == Decimal("3.239")


def test_rounding_rules_are_honored() -> None:
    assert round_money(Decimal("2.345"), places=2, rounding="half_up") == Decimal("2.35")
    assert round_money(Decimal("2.345"), places=2, rounding="half_even") == Decimal("2.34")
    assert round_money(Decimal("2.341"), places=2, rounding="up") == Decimal("2.35")
    assert round_money(Decimal("2.349"), places=2, rounding="down") == Decimal("2.34")
    # Unknown rules fall back to half-up instead of guessing a mode.
    assert round_money(Decimal("2.345"), places=2, rounding="nonsense") == Decimal("2.35")


def test_allocation_sums_to_the_total_without_negative_legs() -> None:
    shares = allocate_cents([Decimal(1), Decimal(1), Decimal(1)], 10)
    assert sum(shares) == 10
    assert all(share >= 0 for share in shares)
    assert allocate_cents([Decimal(1), Decimal(1), Decimal(1)], 1) == [1, 0, 0]
    # Rounding residue lands on the largest remainder, not a fixed slot.
    shares = allocate_cents([Decimal(100), Decimal(1), Decimal(1)], 7)
    assert sum(shares) == 7
    assert shares[0] >= shares[1]


class _Features:
    """A features view that reports every feature as available (or none)."""

    def __init__(self, *, on: bool) -> None:
        self.on = on

    async def available(self, feature: str) -> bool:
        del feature
        return self.on


class _NoQueries:
    """A connection that fails the test if anything queries it."""

    def __getattr__(self, name: str) -> object:
        raise AssertionError(f"unexpected database call: {name}")


@pytest.fixture
def empty_services() -> Iterator[None]:
    """A frozen registry with no provider: the provider module is absent from the build."""
    from erp_core.services import ServiceRegistry, get_service_registry, set_service_registry

    registry = ServiceRegistry()
    registry.freeze()
    previous = get_service_registry()
    set_service_registry(registry)
    try:
        yield
    finally:
        set_service_registry(previous)


@pytest.mark.parametrize("feature_on", [True, False])
async def test_currency_lookups_degrade_without_the_masterdata_provider(
    empty_services: None, feature_on: bool
) -> None:
    """Issue #348: no ``masterdata.currency`` service means the documented fallback."""
    from datetime import date
    from uuid import uuid4

    from erp_invoicing.currency import currency_info, currency_service, quote_rate

    features = _Features(on=feature_on)
    connection: Any = _NoQueries()
    assert await currency_service(features) is None
    assert await currency_info(connection, tenant_id=uuid4(), features=features, code="EUR") is None
    assert (
        await quote_rate(
            connection,
            tenant_id=uuid4(),
            features=features,
            from_code="EUR",
            to_code="USD",
            on_date=date(2026, 1, 1),
        )
        is None
    )


async def test_item_names_degrade_to_ids_without_the_inventory_provider(
    empty_services: None,
) -> None:
    from uuid import uuid4

    from erp_invoicing.sources import item_names

    connection: Any = _NoQueries()
    assert await item_names(connection, tenant_id=uuid4(), item_ids=[uuid4()]) == {}


async def test_source_services_are_required_once_the_feature_is_on(
    empty_services: None,
) -> None:
    """A conversion behind an available feature but without a provider is a wiring bug."""
    from erp_core import errors
    from erp_invoicing.sources import source_for, source_service

    with pytest.raises(errors.IntegrationError, match=r"sales\.invoice_sources"):
        source_service(source_for("sales-order"))


@pytest.mark.parametrize("entity", ["invoicing.SalesInvoice", "invoicing.PurchaseInvoice"])
async def test_manual_invoice_validates_without_the_source_provider(
    empty_services: None, entity: str
) -> None:
    """A build without Sales/Purchasing still submits invoices with no source links."""
    from uuid import uuid4

    from erp_invoicing.documents import INVOICE_KINDS
    from erp_invoicing.source_validation import validate_sources, validation_source

    kind = INVOICE_KINDS[entity]
    header = dict.fromkeys(kind.header_sources)
    lines = [{"qty": 1, "item_id": None, **dict.fromkeys(kind.line_sources)}]
    connection: Any = _NoQueries()
    await validate_sources(
        connection,
        tenant_id=uuid4(),
        spec=validation_source(kind),
        invoice_id=uuid4(),
        header=header,
        lines=lines,
    )


async def test_a_caller_registry_without_the_provider_wins_over_the_process_one() -> None:
    """``services=`` from the caller decides: its missing provider means the fallback."""
    from datetime import date
    from uuid import uuid4

    from erp_core.services import ServiceRegistry, get_service_registry, set_service_registry
    from erp_invoicing.currency import currency_info, quote_rate

    class _Provider:
        async def active_currencies(self, *args: object, **kwargs: object) -> object:
            raise AssertionError("the process registry must not be consulted")

    process = ServiceRegistry()
    process.provide("masterdata.currency", _Provider(), module="masterdata")
    process.freeze()
    caller = ServiceRegistry()
    caller.freeze()
    previous = get_service_registry()
    set_service_registry(process)
    try:
        connection: Any = _NoQueries()
        features = _Features(on=True)
        assert (
            await currency_info(
                connection, tenant_id=uuid4(), features=features, code="EUR", services=caller
            )
            is None
        )
        assert (
            await quote_rate(
                connection,
                tenant_id=uuid4(),
                features=features,
                from_code="EUR",
                to_code="USD",
                on_date=date(2026, 1, 1),
                services=caller,
            )
            is None
        )
    finally:
        set_service_registry(previous)
