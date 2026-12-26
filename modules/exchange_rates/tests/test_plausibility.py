"""Which published rates are believed without asking a person."""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal

import pytest
from erp_exchange_rates.conversion import Conversion
from erp_exchange_rates.plausibility import hold_back

EUR, USD = uuid.UUID(int=1), uuid.UUID(int=2)
MONDAY, TUESDAY, WEDNESDAY = (date(2026, 12, day) for day in (21, 22, 23))


def _published(rate: str) -> Conversion:
    return Conversion(Decimal(rate), "Published", f"1 EUR = {rate} HUF")


@pytest.mark.parametrize(
    ("rate", "believed"),
    [("120", True), ("120.01", False), ("83.34", True), ("83.33", False), ("1", False)],
)
def test_a_fifth_is_the_limit_in_both_directions(rate: str, believed: bool) -> None:
    wanted = {(EUR, TUESDAY): _published(rate)}
    accepted, held = hold_back(wanted, {}, {EUR: Decimal(100)})
    assert (bool(accepted), bool(held)) == (believed, not believed)


def test_only_the_suspicious_currency_and_days_are_held_back() -> None:
    wanted = {
        (EUR, MONDAY): _published("100"),
        (EUR, TUESDAY): _published("1000"),
        (EUR, WEDNESDAY): _published("101"),
        (USD, TUESDAY): _published("5"),
    }
    accepted, held = hold_back(wanted, {}, {})
    assert set(accepted) == {(EUR, MONDAY), (EUR, WEDNESDAY), (USD, TUESDAY)}
    ((item),) = held
    assert (item.day, item.rate, item.last) == (TUESDAY, Decimal(1000), Decimal(100))


def test_a_stored_rate_was_accepted_and_is_the_new_measure() -> None:
    wanted = {(EUR, TUESDAY): _published("200"), (EUR, WEDNESDAY): _published("201")}
    accepted, held = hold_back(wanted, {(EUR, TUESDAY): Decimal(200)}, {EUR: Decimal(100)})
    assert set(accepted) == set(wanted)
    assert held == []


def test_a_stored_day_the_bank_left_out_still_counts() -> None:
    _, held = hold_back(
        {(EUR, WEDNESDAY): _published("100")}, {(EUR, TUESDAY): Decimal(200)}, {EUR: Decimal(100)}
    )
    assert [item.last for item in held] == [Decimal(200)]
