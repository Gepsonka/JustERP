"""Published, inverted and cross rates: exact, one documented rounding."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from erp_exchange_rates.conversion import invert, rates_into
from erp_exchange_rates.providers.base import DayRates, Quote

DAY = date(2026, 12, 23)


def _mnb() -> DayRates:
    quotes = {
        "EUR": Quote("EUR", 1, "HUF", Decimal("366.98")),
        "USD": Quote("USD", 1, "HUF", Decimal("343.45")),
        "JPY": Quote("JPY", 100, "HUF", Decimal("212.28")),
    }
    return DayRates(DAY, "HUF", quotes)


def _ecb() -> DayRates:
    quotes = {
        "USD": Quote("EUR", 1, "USD", Decimal("1.0695")),
        "HUF": Quote("EUR", 1, "HUF", Decimal("365.58")),
        "IDR": Quote("EUR", 1, "IDR", Decimal("19709.66")),
    }
    return DayRates(DAY, "EUR", quotes)


def test_a_rate_into_the_banks_own_currency_stays_as_published() -> None:
    rates = rates_into("HUF", _mnb(), {"EUR", "JPY", "HUF"})
    assert set(rates) == {"EUR", "JPY"}
    assert (str(rates["EUR"].rate), rates["EUR"].method) == ("366.98", "Published")
    # Quoted for 100 yen, stored for one.
    assert (str(rates["JPY"].rate), rates["JPY"].method) == ("2.1228", "Published")
    assert rates["JPY"].published == "100 JPY = 212.28 HUF"


def test_the_ecb_quotes_the_other_way_round() -> None:
    rate = rates_into("EUR", _ecb(), {"USD"})["USD"]
    # 1 / 1.0695 = 0.93501636278634...
    assert (str(rate.rate), rate.method) == ("0.935016362786", "Inverted")


def test_a_cross_rate_is_rounded_once_at_the_end() -> None:
    rate = rates_into("USD", _ecb(), {"HUF", "EUR", "IDR"})
    # 1.0695 / 365.58 = 0.00292548826522238...
    assert (str(rate["HUF"].rate), rate["HUF"].method) == ("0.002925488265", "Cross rate")
    assert rate["HUF"].published == "1 EUR = 365.58 HUF; 1 EUR = 1.0695 USD"
    assert (str(rate["EUR"].rate), rate["EUR"].method) == ("1.0695", "Published")
    # Small currencies keep their digits: 1.0695 / 19709.66 = 0.0000542627320...
    assert str(rate["IDR"].rate) == "0.000054262732"
    # 366.98 / 343.45 = 1.0685107002474...; rounding 1/343.45 first gives 1.06851070035...
    assert str(rates_into("USD", _mnb(), {"EUR"})["EUR"].rate) == "1.068510700247"
    # 19709.66 / 365.58 = 53.913397888287...; rounding 1/365.58 first gives 53.913397886...
    assert str(rates_into("IDR", _ecb(), {"HUF"})["HUF"].rate) == "53.913397888287"


def test_rounding_is_half_up_at_twelve_decimals() -> None:
    half = Quote("AAA", 1, "HUF", Decimal("0.0000000000005"))
    below = Quote("BBB", 1, "HUF", Decimal("1.00000000000049"))
    rates = rates_into("HUF", DayRates(DAY, "HUF", {"AAA": half, "BBB": below}), {"AAA", "BBB"})
    assert rates["AAA"].rate == Decimal("0.000000000001")
    assert str(rates["BBB"].rate) == "1"


def test_unquoted_currencies_are_left_out() -> None:
    assert set(rates_into("HUF", _mnb(), {"USD", "XAF"})) == {"USD"}
    assert rates_into("XAF", _mnb(), {"USD"}) == {}


def test_large_values_keep_every_digit() -> None:
    value = Decimal("123456789012.123456789012")
    day = DayRates(DAY, "HUF", {"XBT": Quote("XBT", 1, "HUF", value)})
    assert rates_into("HUF", day, {"XBT"})["XBT"].rate == value


def test_invert() -> None:
    assert str(invert(Decimal(400))) == "0.0025"
    assert str(invert(Decimal(3))) == "0.333333333333"
