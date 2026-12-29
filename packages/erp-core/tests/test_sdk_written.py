"""Numbers and dates are read as the person writes them, or refused (issue #546).

The tables hold what each written value means with a decimal comma, with a decimal
point and when nobody said it; ``None`` is a refusal. They were written by hand.
"""

from __future__ import annotations

import random
from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta, timezone
from decimal import Decimal
from typing import Any

import pytest
from erp_core.sdk.files import plain_cell, safe_cell
from erp_core.sdk.written import (
    DATE_ORDERS,
    DECIMAL_SIGNS,
    DateOrder,
    DecimalSign,
    csv_delimiter,
    cut_decimals,
    is_standard_date,
    orders_of,
    read_amount,
    read_date,
    read_datetime,
    read_number,
    read_percent,
    read_time,
    signs_of,
    usual_date_order,
    usual_decimal_sign,
    write_number,
)

NBSP, NARROW, THIN = "\u00a0", "\u202f", "\u2009"

#: Written value, then what it is with "," and with "." as decimal sign, and with no sign given.
NUMBERS: list[tuple[str, str | None, str | None, str | None]] = [
    # Digits only are the same everywhere.
    ("0", "0", "0", "0"),
    ("7", "7", "7", "7"),
    ("1234", "1234", "1234", "1234"),
    ("007", "7", "7", "7"),
    ("-15", "-15", "-15", "-15"),
    # One separator that can only be the decimal sign.
    ("1234,56", "1234.56", None, None),
    ("1234.56", None, "1234.56", "1234.56"),
    ("1,5", "1.5", None, None),
    ("1.5", None, "1.5", "1.5"),
    ("0,234", "0.234", None, None),
    ("0.234", None, "0.234", "0.234"),
    ("1234,567", "1234.567", None, None),
    ("1234.567", None, "1234.567", "1234.567"),
    ("12,3456", "12.3456", None, None),
    ("12.3456", None, "12.3456", "12.3456"),
    ("-0,5", "-0.5", None, None),
    (",5", "0.5", None, None),
    (".5", None, "0.5", None),
    # The ones that were read wrong: only the chosen sign tells.
    ("1,234", "1.234", "1234", None),
    ("1.234", "1234", "1.234", None),
    ("12.500", "12500", "12.500", None),
    ("-999,999", "-999.999", "-999999", None),
    # Thousands in the right places.
    ("1.234,56", "1234.56", None, None),
    ("1,234.56", None, "1234.56", None),
    ("1.234.567", "1234567", None, None),
    ("1,234,567", None, "1234567", None),
    ("1.234.567,8", "1234567.8", None, None),
    ("1 234 567,8", "1234567.8", None, None),
    ("1 234 567.8", None, "1234567.8", None),
    ("1 234", "1234", "1234", None),
    (f"1{NBSP}234,56", "1234.56", None, None),
    (f"1{NARROW}234,56", "1234.56", None, None),
    (f"1{THIN}234.56", None, "1234.56", None),
    ("12'345.60", None, "12345.60", None),
    ("12\u2019345.60", None, "12345.60", None),
    ("12'345,60", "12345.60", None, None),
    # Thousands in the wrong places, or of two kinds.
    ("1,23,4", None, None, None),
    ("12,34,567", None, None, None),
    ("1234.567,8", None, None, None),
    ("1.23,4", None, None, None),
    ("0.234,5", None, None, None),
    ("1 23", None, None, None),
    ("1  234", None, None, None),
    ("1 234.567,8", None, None, None),
    ("1.234 567", None, None, None),
    ("1,234,56", None, None, None),
    ("1.2.3", None, None, None),
    # Signs.
    ("+5", "5", "5", None),
    ("\u22125,5", "-5.5", None, None),
    ("- 5", "-5", "-5", None),
    ("1234,56-", "-1234.56", None, None),
    ("(1.234,50)", "-1234.50", None, None),
    ("(5)", "-5", "-5", None),
    ("(-5)", None, None, None),
    ("-5-", None, None, None),
    ("--5", None, None, None),
    ("(5", None, None, None),
    ("(55", None, None, None),
    ("55)", None, None, None),
    ("5+", None, None, None),
    ("\u20135", None, None, None),
    ("-0", "0", "0", "0"),
    # What is no number, or not clearly one.
    ("", None, None, None),
    ("-", None, None, None),
    (",", None, None, None),
    ("5,", None, None, None),
    ("5.", None, None, None),
    ("1234,-", None, None, None),
    ("1e5", None, None, None),
    ("1,23457E+11", None, None, None),
    ("1_000", None, None, None),
    ("NaN", None, None, None),
    ("Infinity", None, None, None),
    ("\u0661\u0662", None, None, None),
    ("\uff11\uff12", None, None, None),
    ("12abc", None, None, None),
    ("0x10", None, None, None),
    ("1/2", None, None, None),
    # Another kind of thing than a bare number.
    ("27%", None, None, None),
    ("1234 Ft", None, None, None),
    ("5 kg", None, None, None),
    ("#N/A", None, None, None),
]

MONEY: list[tuple[str, str | None, str | None, str | None]] = [
    ("1 234,56 Ft", "1234.56", None, "HUF"),
    ("1 234 Ft", "1234", "1234", "HUF"),
    (f"-{NBSP}1{NBSP}234{NBSP}Ft", "-1234", "-1234", "HUF"),
    ("1.234,56 \u20ac", "1234.56", None, "EUR"),
    ("\u20ac1,234.56", None, "1234.56", "EUR"),
    ("-\u20ac5.00", None, "-5.00", "EUR"),
    ("\u20ac-5.00", None, "-5.00", "EUR"),
    ("$(1,234.50)", None, "-1234.50", "$"),
    (" $ (5.00) ", None, "-5.00", "$"),
    ("($5.00)", None, "-5.00", "$"),
    ("EUR 5", "5", "5", "EUR"),
    ("5EUR", "5", "5", "EUR"),
    ("12,50 z\u0142", "12.50", None, "PLN"),
    ("99,- Ft", None, None, None),
    ("5 XYZ", None, None, None),
    ("5 eur", None, None, None),
    ("EUR 5 EUR", None, None, None),
    ("EUR", None, None, None),
    ("5 USD EUR", None, None, None),
]

D = date(2026, 4, 3)
MARCH = date(2026, 3, 4)
#: Written date, then what it is with the year, the day or the month first, and with no order.
DATES: list[tuple[str, date | None, date | None, date | None, date | None]] = [
    ("2026-04-03", D, D, D, D),
    ("2026-4-3", D, None, None, None),
    ("2026/04/03", D, None, None, None),
    ("2026.04.03", D, None, None, None),
    ("2026.04.03.", D, None, None, None),
    ("2026. 04. 03.", D, None, None, None),
    (f"2026.{NBSP}04.{NBSP}03.", D, None, None, None),
    ("03.04.2026", None, D, MARCH, None),
    ("3.4.2026", None, D, MARCH, None),
    ("3. 4. 2026", None, D, MARCH, None),
    ("04/03/2026", None, MARCH, D, None),
    ("4/3/2026", None, MARCH, D, None),
    ("03-04-2026", None, D, MARCH, None),
    ("31.12.2026", None, date(2026, 12, 31), None, None),
    ("12/31/2026", None, None, date(2026, 12, 31), None),
    ("2026-02-30", None, None, None, None),
    ("2026-13-01", None, None, None, None),
    ("29.02.2025", None, None, None, None),
    ("03.04.26", None, None, None, None),
    ("26-04-03", None, None, None, None),
    ("03.04/2026", None, None, None, None),
    ("2026. 04.03.", None, None, None, None),
    ("2026-04-03.", None, None, None, None),
    ("20260403", None, None, None, None),
    ("2026-W14-5", None, None, None, None),
    ("3 April 2026", None, None, None, None),
    ("46115", None, None, None, None),
    ("tomorrow", None, None, None, None),
    # The day of a point in time.
    ("2026-04-03T23:30:00+00:00", D, D, D, D),
    ("2026. 04. 03. 9:05", D, None, None, None),
    ("4/3/2026 2:30 PM", None, MARCH, D, None),
    ("2026-04-03 25:00", None, None, None, None),
]


def _or_none(read: Callable[..., Any], *args: Any) -> Any:
    try:
        return read(*args)
    except ValueError:
        return None


@pytest.mark.parametrize(("text", "comma", "point", "unsaid"), NUMBERS)
def test_a_number_is_read_as_the_chosen_sign_says(
    text: str, comma: str | None, point: str | None, unsaid: str | None
) -> None:
    for sign, meant in ((",", comma), (".", point), (None, unsaid)):
        read = _or_none(read_number, text, sign)
        assert read == (None if meant is None else Decimal(meant)), (text, sign)
        assert read is None or read or not read.is_signed(), "no minus zero"
        # Blanks around it say nothing.
        assert _or_none(read_number, f" {text}{NBSP}", sign) == read
    assert signs_of(text) == {
        sign for sign, meant in ((",", comma), (".", point)) if meant is not None
    }


@pytest.mark.parametrize(("text", "comma", "point", "currency"), MONEY)
def test_an_amount_may_name_its_currency(
    text: str, comma: str | None, point: str | None, currency: str | None
) -> None:
    for sign, meant in ((",", comma), (".", point), (None, None)):
        assert _or_none(read_amount, text, sign) == (
            None if meant is None else (Decimal(meant), currency)
        ), (text, sign)
        assert _or_none(read_number, text, sign) is None


def test_a_percent_sign_belongs_to_percentages_only() -> None:
    for text, meant in (("27%", 27), ("27 %", 27), ("-2,5%", "-2.5"), ("27", 27)):
        assert read_percent(text, ",") == Decimal(meant)
    for text in ("%27", "27%%", "2.5%", "27‰"):
        assert _or_none(read_percent, text, ",") is None
    assert _or_none(read_percent, "27%", None) is None


@pytest.mark.parametrize(("text", "ymd", "dmy", "mdy", "unsaid"), DATES)
def test_a_date_is_read_in_the_chosen_order(
    text: str, ymd: date | None, dmy: date | None, mdy: date | None, unsaid: date | None
) -> None:
    by_order: dict[DateOrder | None, date | None] = {
        "ymd": ymd,
        "dmy": dmy,
        "mdy": mdy,
        None: unsaid,
    }
    for order, meant in by_order.items():
        assert _or_none(read_date, text, order) == meant, (text, order)
    assert orders_of(text) == {order for order in DATE_ORDERS if by_order[order]}


@pytest.mark.parametrize(
    ("text", "meant"),
    [
        ("9:05", time(9, 5)),
        ("09:05:07", time(9, 5, 7)),
        ("14:30:15.25", time(14, 30, 15, 250_000)),
        ("14:30:15.1234560", time(14, 30, 15, 123_456)),
        ("2:30 PM", time(14, 30)),
        (f"2:30{NARROW}pm", time(14, 30)),
        ("12:00 AM", time(0)),
        ("12:00 PM", time(12)),
        ("13:00 PM", None),
        ("0:30 AM", None),
        ("24:00", None),
        ("9:60", None),
        ("12.5", None),
        ("1430", None),
        ("14", None),
        ("14:30Z", None),
    ],
)
def test_a_time_of_day(text: str, meant: time | None) -> None:
    assert _or_none(read_time, text) == meant


def test_a_point_in_time_keeps_its_offset_and_has_none_otherwise() -> None:
    east = timezone(timedelta(hours=2))
    for text, meant in (
        ("2026-04-03T10:00:00+00:00", datetime(2026, 4, 3, 10, tzinfo=UTC)),
        ("2026-04-03T10:00:00Z", datetime(2026, 4, 3, 10, tzinfo=UTC)),
        ("2026-04-03 10:00:00+02", datetime(2026, 4, 3, 10, tzinfo=east)),
        ("03.04.2026 10:00 +0200", datetime(2026, 4, 3, 10, tzinfo=east)),
        ("2026-04-03T10:00:00-03:30", datetime(2026, 4, 3, 13, 30, tzinfo=UTC)),
        ("03.04.2026 10:00", datetime(2026, 4, 3, 10)),  # noqa: DTZ001 no offset in the text
        ("03.04.2026", datetime(2026, 4, 3)),  # noqa: DTZ001 no offset in the text
    ):
        read = read_datetime(text, "dmy")
        assert (read, read.tzinfo is None) == (meant, meant.tzinfo is None), text
    assert is_standard_date("2026-04-03T10:00:00Z")
    assert not is_standard_date("2026. 04. 03. 10:00")


def _ways_to_write(value: Decimal, sign: DecimalSign, chance: random.Random) -> list[str]:
    """``value`` as programs in different countries write it."""
    digits = format(abs(value), "f")
    whole, _, part = digits.partition(".")
    end = f"{sign}{part}" if part else ""
    texts = [whole + end]
    if len(whole) > 3:
        for by in (" ", NBSP, NARROW, "'", "\u2019", "." if sign == "," else ","):
            texts.append(f"{int(whole):,}".replace(",", by) + end)
    text = chance.choice(texts)
    if value >= 0:
        return [text, f"+{text}", f" {text} "]
    return [f"-{text}", f"\u2212{text}", f"{text}-", f"({text})", f"- {text}"]


def test_a_number_survives_every_way_of_writing_it() -> None:
    chance = random.Random(546)
    for _ in range(20_000):
        places = chance.randint(0, 6)
        value = Decimal(chance.randint(-(10**11), 10**11)).scaleb(-places)
        sign = chance.choice(DECIMAL_SIGNS)
        for text in _ways_to_write(value, sign, chance):
            assert read_number(text, sign) == value, text
            assert sign in signs_of(text)
        # What JustERP writes itself has one meaning, in every language.
        own = write_number(value, sign)
        assert {read_number(own, way) for way in signs_of(own)} == {value}, own
        assert read_number(write_number(value), None) == value


def test_a_date_survives_every_way_of_writing_it() -> None:
    chance = random.Random(546)
    first = date(1800, 1, 1).toordinal()
    for _ in range(20_000):
        day = date.fromordinal(first + chance.randrange(150_000))
        order = chance.choice(DATE_ORDERS)
        by = chance.choice(("-", "/", ".", ". "))
        filled = chance.random() < 0.5
        parts = {
            "y": f"{day.year:04}",
            "m": f"{day.month:02}" if filled else str(day.month),
            "d": f"{day.day:02}" if filled else str(day.day),
        }
        text = by.join(parts[part] for part in order) + ("." if by == ". " else "")
        assert read_date(text, order) == day, text
        moment = datetime.combine(day, time(chance.randrange(24), chance.randrange(60)))
        assert read_datetime(f"{text} {moment:%H:%M}", order) == moment
        assert read_datetime(f"{text} {moment:%I:%M %p}", order) == moment
        assert read_date(day.isoformat(), None) == day


def test_what_is_usual_in_a_language() -> None:
    usual = {
        language: (usual_decimal_sign(language), usual_date_order(language))
        for language in ("en", "en-GB", "hu", "de", "fr", "sv", "de-CH", "ar", "xx")
    }
    assert usual == {
        "en": (".", "mdy"),
        "en-GB": (".", "dmy"),
        "hu": (",", "ymd"),
        "de": (",", "dmy"),
        "fr": (",", "dmy"),
        "sv": (",", "ymd"),
        "de-CH": (".", "dmy"),
        "ar": (".", "dmy"),
        "xx": (".", "mdy"),
    }


@pytest.mark.parametrize(
    ("text", "delimiter"),
    [
        ("Name;Price\nA;1,5\nB;2,5\n", ";"),
        ("Name,Price\nA,1.5\n", ","),
        ('Name,Price\nA,"1,5"\n', ","),
        ("Name\tPrice\nA\t1,5\n", "\t"),
        ("Price, net;Qty\n1,5;2\n", ";"),
        ('Name,Note\nA,"x; y"\nB,z\n', ","),
        ('"Name; first",Price\nA,1.5\n', ","),
        ("Name, first, last;Price\nA;1.5\nB;2.5\n", ";"),
    ],
)
def test_decimal_commas_do_not_hide_the_delimiter(text: str, delimiter: str) -> None:
    assert csv_delimiter(text) == delimiter


@pytest.mark.parametrize(
    ("pairs", "place"),
    [
        ([("1234", "56")], 0),
        ([("500", ""), (" -7", "5"), ("1234", "56 ")], 2),
        ([("7", "5")], None),  # one digit alone is too little to ask about
        ([("1234", "56"), ("8", "rent")], None),
        ([("1234", "56"), ("8.25", "10")], None),
        ([("1234", "56"), ("8", "100")], None),
        ([("1234", "56"), ("", "10")], None),
        ([("", ""), ("7", "")], None),
        ([], None),
    ],
)
def test_a_cut_number_is_asked_about_only_if_every_row_looks_cut(
    pairs: list[tuple[str, str]], place: int | None
) -> None:
    assert cut_decimals(pairs) == place


def test_a_single_column_keeps_its_decimal_commas() -> None:
    assert csv_delimiter("Price\n1,5\n2,5\n") != ","


@pytest.mark.parametrize(
    "text",
    [
        "=1+1",
        "'=1+1",
        "''=1",
        "+36 30 123",
        "-5",
        "'-5",
        "'",
        "''",
        "'abc",
        "@x",
        "\tx",
        " =x",
        "-a",
        "",
    ],
)
def test_the_quote_of_a_cell_comes_off_again(text: str) -> None:
    assert plain_cell(safe_cell(text)) == text
    assert not safe_cell(text).lstrip().startswith(("=", "+", "@"))


def test_a_long_negative_number_keeps_all_its_digits() -> None:
    """Python's own minus rounds to 28 digits."""
    digits = "1" * 35
    for text in (f"-{digits},55", f"({digits},55)", f"{digits},55-"):
        assert str(read_number(text, ",")) == f"-{digits}.55"
    assert str(read_number(f"-{digits}.55", None)) == f"-{digits}.55"
    assert str(read_number("-0", ".")) == "0"
