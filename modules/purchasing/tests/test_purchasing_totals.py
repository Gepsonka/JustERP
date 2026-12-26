"""Purchasing totals unit tests (issue #49).

Pure tests: no database needed. They pin the server-side money formula
(line amount, header totals, approval value) and the currency rounder
contract — the masterdata service when present, 2-decimal half-up
otherwise — so order hooks and API tests share one formula.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from uuid import uuid4

import pytest
from erp_purchasing import approval
from erp_purchasing.approval import DIRECTOR_ONLY, OrderRate, order_approval, positive_total
from erp_purchasing.totals import (
    OrderLineInput,
    compute_line_amount,
    compute_order_totals,
    resolve_rounder,
    to_decimal,
)


class _NoServices:
    """Service registry without providers (``optional`` reads as absent)."""

    def optional(self, name: str) -> Any:
        del name
        return None


class _CurrencyServices:
    """Registry with a ``masterdata.currency``-shaped provider."""

    def __init__(self, provider: Any) -> None:
        self._provider = provider

    def optional(self, name: str) -> Any:
        assert name == "masterdata.currency"
        return self._provider


class _CurrencyProvider:
    """Currency service double recording its inputs."""

    def __init__(self) -> None:
        self.calls: list[tuple[Any, int]] = []

    def round(self, amount: Any, *, decimal_places: int, rounding: str = "half_up") -> Decimal:
        del rounding
        self.calls.append((amount, decimal_places))
        return Decimal(amount).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def test_to_decimal_coerces_without_float() -> None:
    assert to_decimal(Decimal("1.5")) == Decimal("1.5")
    assert to_decimal(3) == Decimal(3)
    assert to_decimal("2.25") == Decimal("2.25")


def test_line_amount_is_rounded_net_and_rounds_half_up() -> None:
    line = OrderLineInput(qty=Decimal(3), rate=Decimal("19.995"), tax_rate=Decimal("7.5"))
    assert compute_line_amount(line) == Decimal("59.99")


def test_line_amount_accepts_plain_mappings_and_missing_tax() -> None:
    assert compute_line_amount({"qty": 10, "rate": "100", "tax_rate": None}) == Decimal("1000.00")
    assert compute_line_amount({"qty": "2", "rate": "5"}) == Decimal("10.00")


def test_order_totals_sum_rounded_slices() -> None:
    totals = compute_order_totals(
        [
            {"qty": "10", "rate": "100", "tax_rate": "10"},
            {"qty": "3", "rate": "19.995", "tax_rate": "7.5"},
        ]
    )
    assert totals.subtotal == Decimal("1059.99")
    assert totals.tax_total == Decimal("104.50")
    assert totals.grand_total == Decimal("1164.49")


def test_order_totals_empty_is_zero() -> None:
    totals = compute_order_totals([])
    assert (totals.subtotal, totals.tax_total, totals.grand_total) == (
        Decimal("0.00"),
        Decimal("0.00"),
        Decimal("0.00"),
    )


def test_the_approval_value_ignores_negative_lines_and_rounds_up() -> None:
    lines = [
        {"qty": "10", "rate": "100000", "tax_rate": "10"},
        {"qty": "1", "rate": "-950000", "tax_rate": "10"},
        {"qty": "1", "rate": None, "tax_rate": None},
    ]
    total = positive_total(lines, resolve_rounder(None))
    assert total == Decimal("1100000.00")
    basis = order_approval(
        total, rate=OrderRate(Decimal("0.0000333"), Decimal("0.0000333")), limit=5000
    )
    assert (basis.approval_cents, basis.approval_limit_cents) == (3663, 5000)
    # A fraction of a cent above the limit is above the limit.
    above = order_approval(Decimal("50.001"), rate=None, limit=5000)
    assert above.approval_cents == 5001
    unchecked = order_approval(Decimal(0), rate=OrderRate(Decimal(1), None), limit=5000)
    assert (unchecked.approval_cents, unchecked.approval_limit_cents) == (0, DIRECTOR_ONLY)
    # The higher of the two rates counts, whichever way they differ.
    for rate, quote in (("1.9", "2"), ("2", "1.9")):
        valued = order_approval(
            Decimal(10), rate=OrderRate(Decimal(rate), Decimal(quote)), limit=5000
        )
        assert (valued.exchange_rate, valued.approval_cents) == (Decimal(rate), 2000)


def test_the_approval_value_rounds_each_line_like_the_order() -> None:
    lines = [{"qty": "1", "rate": "0.005", "tax_rate": None}] * 3
    assert positive_total(lines, resolve_rounder(None)) == Decimal("0.03")


@pytest.mark.parametrize("rounding", ["half_up", "half_even", "up", "down"])
@pytest.mark.parametrize("places", [0, 2, 3])
def test_the_approval_value_is_the_grand_total(places: int, rounding: str) -> None:
    """Also where tax on the unrounded line would give another amount (#440)."""
    round_amount = resolve_rounder(None, places=places, rounding=rounding)
    unit = Decimal(1).scaleb(-places)
    lines = [
        {"qty": qty, "rate": Decimal(rate) * unit, "tax_rate": tax}
        for qty in ("1", "3", "2.5")
        for rate in ("8.52", "8.48", "33.335", "0.4", "1000")
        for tax in ("0", "5", "27", "50")
    ]
    for line in lines:
        total = compute_order_totals([line], round_amount).grand_total
        assert positive_total([line], round_amount) == total, line
    whole = compute_order_totals(lines, round_amount)
    assert positive_total(lines, round_amount) == whole.grand_total


async def test_a_quote_too_small_to_round_is_still_a_rate(monkeypatch: pytest.MonkeyPatch) -> None:
    async def quoted(*_args: Any, **_kwargs: Any) -> Decimal:
        return Decimal("0.0000004")

    monkeypatch.setattr(approval, "_latest_quote", quoted)
    rate = await approval.order_rate(
        None,
        None,
        tenant_id=uuid4(),
        currency="VND",
        base="KWD",
        entered=None,
        tolerance=Decimal(10),
    )
    assert rate == OrderRate(Decimal("0.0000004"), Decimal("0.0000004"))


def test_resolve_rounder_falls_back_without_masterdata() -> None:
    rounder = resolve_rounder(_NoServices())
    assert rounder(Decimal("59.985")) == Decimal("59.99")
    assert resolve_rounder(None)(Decimal("1.005")) == Decimal("1.01")


def test_tax_is_charged_on_the_rounded_line_like_on_an_invoice() -> None:
    """50% of 0.09 is 0.05; of the unrounded 0.0852 it would be 0.04 (issue #440)."""
    line = OrderLineInput(qty=Decimal(1), rate=Decimal("0.0852"), tax_rate=Decimal(50))
    assert compute_order_totals([line], resolve_rounder(None)).tax_total == Decimal("0.05")


def test_the_currencys_own_places_and_rule_apply() -> None:
    whole = resolve_rounder(None, places=0, rounding="half_even")
    assert whole(Decimal("2.5")) == Decimal(2)
    assert resolve_rounder(None, places=3)(Decimal("1.0005")) == Decimal("1.001")


def test_resolve_rounder_uses_currency_service_when_present() -> None:
    provider = _CurrencyProvider()
    rounder = resolve_rounder(_CurrencyServices(provider))
    assert rounder(Decimal("59.985")) == Decimal("59.99")
    assert provider.calls == [(Decimal("59.985"), 2)]


async def test_print_formats_skip_without_the_printing_provider() -> None:
    """Issue #348: printing absent from the build means no formats, no error."""
    from uuid import uuid4

    from erp_core.services import ServiceRegistry, get_service_registry, set_service_registry
    from erp_purchasing.fixtures import ensure_default_formats

    class _NoQueries:
        def __getattr__(self, name: str) -> object:
            raise AssertionError(f"unexpected database call: {name}")

    registry = ServiceRegistry()
    registry.freeze()
    previous = get_service_registry()
    set_service_registry(registry)
    try:
        connection: Any = _NoQueries()
        assert await ensure_default_formats(connection, tenant_id=uuid4()) == []
    finally:
        set_service_registry(previous)
