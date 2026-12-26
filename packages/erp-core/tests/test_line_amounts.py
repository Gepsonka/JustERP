"""The shared line pricing, and the shares of a line billed in parts (issue #440)."""

from __future__ import annotations

import random
from collections.abc import Callable
from decimal import Decimal

import pytest
from erp_core.line_amounts import NOTHING, LineAmounts, LinePart, part_amounts, price_amounts
from erp_core.tax.types import ROUNDINGS

D = Decimal


def test_every_step_is_rounded_to_the_currency() -> None:
    priced = price_amounts(
        D("3"),
        D("33.335"),
        discount_percent=D("12.5"),
        tax_rate=D(27),
        places=2,
        rounding="half_up",
    )
    # 100.005 -> 100.01; 12.50125 -> 12.50; 27% of 87.51 = 23.6277 -> 23.63.
    assert priced == LineAmounts(D("100.01"), D("12.50"), D("23.63"))
    assert (priced.net, priced.total) == (D("87.51"), D("111.14"))


@pytest.mark.parametrize(
    ("rate", "rounding", "gross"),
    [
        ("2.5", "half_up", "3"),
        ("2.5", "half_even", "2"),
        ("3.5", "half_even", "4"),
        ("2.51", "up", "3"),
        ("2.51", "down", "2"),
    ],
)
def test_the_currencys_rounding_rule_applies(rate: str, rounding: str, gross: str) -> None:
    assert price_amounts(D(1), D(rate), places=0, rounding=rounding).gross == D(gross)


def test_an_unknown_rounding_rule_is_refused() -> None:
    with pytest.raises(KeyError):
        price_amounts(D(1), D(1), places=2, rounding="bankers")


@pytest.mark.parametrize("rounding", sorted(ROUNDINGS))
@pytest.mark.parametrize("places", [0, 2, 3])
def test_parts_add_up_to_the_whole_and_are_never_negative(places: int, rounding: str) -> None:
    """Random lines, split at random and taken in turn."""
    rng = random.Random(440)
    for _ in range(200):
        rate = D(rng.randrange(1, 200_000)) / 1000
        discount = rng.choice([D(0), D(10), D("33.33"), D(100)])
        tax = rng.choice([D(0), D(5), D(27)])

        def price(
            qty: Decimal, rate: Decimal = rate, discount: Decimal = discount, tax: Decimal = tax
        ) -> LineAmounts:
            return price_amounts(
                qty,
                rate,
                discount_percent=discount,
                tax_rate=tax,
                places=places,
                rounding=rounding,
            )

        cuts = [D(rng.randrange(1, 50)) / 10 for _ in range(rng.randrange(1, 12))]
        whole = LinePart(sum(cuts, D(0)), price(sum(cuts, D(0))))
        taken: list[LinePart] = []
        for qty in cuts:
            part = part_amounts(qty, whole=whole, taken=taken, price=price)
            assert min(part.gross, part.discount, part.net, part.tax) >= 0
            taken.append(LinePart(qty, part))
        assert sum((part.amounts for part in taken), NOTHING) == whole.amounts


def test_the_last_part_takes_what_the_whole_document_shows() -> None:
    """The whole may itself be a share, a cent off its own arithmetic."""

    def price(qty: Decimal) -> LineAmounts:
        return price_amounts(qty, D("33.335"), places=2, rounding="half_up")

    whole = LinePart(D(2), LineAmounts(D("66.66"), D(0), D(0)))
    first = part_amounts(D(1), whole=whole, taken=[], price=price)
    last = part_amounts(D(1), whole=whole, taken=[LinePart(D(1), first)], price=price)
    assert (first.gross, last.gross) == (D("33.34"), D("33.32"))


def test_a_part_after_more_than_its_share_is_free() -> None:
    def price(qty: Decimal) -> LineAmounts:
        return price_amounts(qty, D("0.01"), places=2, rounding="half_up")

    taken = [LinePart(D(1), LineAmounts(D("0.05"), D(0), D(0)))]
    part = part_amounts(D(1), whole=LinePart(D(9), price(D(9))), taken=taken, price=price)
    assert part == NOTHING


def test_cancelled_and_rebilled_parts_still_add_up() -> None:
    """Many small parts, some cancelled and billed again in another split."""
    rng = random.Random(446)
    for _ in range(1500):
        rate = D(rng.randrange(1, 3000)) / 1000
        discount = rng.choice([D(0), D("0.5"), D("12.5"), D("99.5")])
        tax = rng.choice([D(0), D(5), D(27)])

        def price(
            qty: Decimal, rate: Decimal = rate, discount: Decimal = discount, tax: Decimal = tax
        ) -> LineAmounts:
            return price_amounts(
                qty, rate, discount_percent=discount, tax_rate=tax, places=2, rounding="half_up"
            )

        count = rng.randrange(2, 25)
        whole = LinePart(D(count), price(D(count)))
        taken: list[LinePart] = []

        def bill(
            qty: Decimal,
            taken: list[LinePart] = taken,
            whole: LinePart = whole,
            price: Callable[[Decimal], LineAmounts] = price,
        ) -> None:
            part = part_amounts(qty, whole=whole, taken=taken, price=price)
            assert min(part.gross, part.discount, part.net, part.tax) >= 0
            taken.append(LinePart(qty, part))

        for _ in range(count):
            bill(D(1))
        for _ in range(rng.randrange(1, 4)):
            cancelled = rng.sample(range(count), rng.randrange(1, count + 1))
            taken[:] = [part for index, part in enumerate(taken) if index not in cancelled]
            for _ in cancelled:
                bill(D(1))
        assert sum((part.amounts for part in taken), NOTHING) == whole.amounts
