"""Per-side server formatting tests (issue #254 §7): Babel-backed helpers.

Cross-implementation pinning lives in the shared vectors; these cover
the tenant-facing helpers (time zones, lists, relative time, first
weekday) plus locales whose CLDR spellings drift between revisions.
"""

from __future__ import annotations

from datetime import UTC, datetime, time

import pytest
from erp_core.i18n.formats import (
    RenderContext,
    decimal_places,
    first_weekday,
    format_currency,
    format_date,
    format_datetime,
    format_integer,
    format_list,
    format_month,
    format_number,
    format_percent,
    format_relative_time,
    format_time,
    plural_category,
    supported_locale,
    text_direction,
)


def test_a_number_of_any_length_is_formatted_in_full() -> None:
    """Babel counts with 28 digits: one more was rounded, and two were an error."""
    long = "-" + "9" * 40 + ".125"
    assert decimal_places(long) == 3
    shown = "-9," + ",".join(["999"] * 13)
    assert format_number(long, locale="en", decimals=3) == f"{shown}.125"
    assert format_number(long, locale="en") == f"{shown}.125"
    assert format_number("1" * 30, locale="de", decimals=0) == ".".join(["111"] * 10)
    # The decimals that the caller asks for need room too.
    assert format_number("1" * 27, locale="en", decimals=6) == ",".join(["111"] * 9) + ".000000"
    assert format_number("0.5", locale="en", decimals=30) == "0.5" + "0" * 29


def test_format_number_groups_per_locale() -> None:
    assert format_number(1234.5, locale="en") == "1,234.5"
    assert format_number(1234.5, locale="de") == "1.234,5"
    assert format_number(1234.5, locale="ja") == "1,234.5"
    assert format_integer(1234.4, locale="de") == "1.234"


def test_text_keeps_every_digit() -> None:
    """Amounts are text in JSON; as a float a large one loses its cents."""
    assert format_number("9999999999999999.99", locale="en", decimals=2) == (
        "9,999,999,999,999,999.99"
    )
    assert format_currency("9999999999999999.99", "USD", locale="en") == (
        "$9,999,999,999,999,999.99"
    )
    assert format_currency("0.0035", "USD", locale="en") == "$0.00"
    assert format_currency("0.0035", "USD", locale="en", exact=True) == "$0.0035"
    assert format_currency("12.5", "USD", locale="en", exact=True) == "$12.50"
    with pytest.raises(ValueError, match="must be a number"):
        format_number("twelve", locale="en")
    assert [decimal_places(value) for value in ("12.50", "100", 3, 0.25, "NaN")] == [1, 0, 0, 2, 0]


def test_format_currency_per_locale() -> None:
    rendered = format_currency(1234.56, "EUR", locale="de")
    assert "1.234,56" in rendered
    assert "€" in rendered
    assert format_currency(1234.56, "USD", locale="en") == "$1,234.56"


def test_format_currency_never_hides_stored_fillér() -> None:
    assert format_currency(301.50, "HUF", locale="hu") == "301,50\u00a0Ft"
    assert format_currency(100.50, "HUF", locale="hu") == "100,50\u00a0Ft"
    assert format_currency(0.40, "HUF", locale="hu") == "0,40\u00a0Ft"
    assert format_currency(302, "HUF", locale="hu") == "302\u00a0Ft"
    assert format_currency(-301.50, "huf", locale="hu") == "-301,50\u00a0Ft"
    assert format_currency(301.50, "HUF", locale="en") == "HUF301.50"
    assert format_currency(301.50, "HUF", locale="ja") == "HUF301.50"
    assert "1\u00a0301,50" in format_currency(1301.50, "EUR", locale="hu")
    assert format_currency(301.5, "JPY", locale="ja") == "￥302"
    assert format_currency(301.5, "KWD", locale="en") == "KWD301.500"
    assert format_currency(302, "EUR", locale="hu") == "302,00\u00a0EUR"
    assert format_currency(302, "HUF", locale="hu", display="code") == "302\u00a0HUF"


def test_hungarian_dates_and_week_start() -> None:
    assert format_date("2026-01-02", locale="hu") == "2026. jan. 2."
    assert format_month("2026-01-02", locale="hu") == "2026. jan."
    assert first_weekday("hu") == 0
    assert format_time(time(14, 7), locale="hu") == "14:07"
    assert format_time("14:07:00", locale="hu") == "14:07"


def test_format_percent_per_locale() -> None:
    assert format_percent(0.25, locale="en") == "25%"
    assert "25" in format_percent(0.25, locale="de")


def test_stable_english_dates() -> None:
    assert format_date("2025-01-12T00:00:00Z", locale="en") == "Jan 12, 2025"
    assert format_date("2025-01-12T00:00:00Z", locale="en", style="short") == "1/12/25"
    assert format_month("2025-01-12", locale="en") == "Jan 2025"
    assert format_time("2025-01-12T12:30:00Z", locale="en") == "12:30\u202fPM"


def test_format_datetime_applies_time_zone() -> None:
    rendered = format_datetime("2025-01-12T12:30:00Z", locale="en", time_zone="Europe/Vienna")
    assert "Jan 12, 2025" in rendered
    assert "1:30" in rendered


def test_format_list_joins_names() -> None:
    assert format_list(["a", "b", "c"], locale="en") == "a, b, and c"
    assert "und" in format_list(["a", "b"], locale="de")


def test_format_relative_time_picks_largest_unit() -> None:
    now = datetime(2025, 6, 1, 12, tzinfo=UTC)
    assert (
        format_relative_time(datetime(2025, 6, 1, 11, tzinfo=UTC), locale="en", now=now)
        == "1 hour ago"
    )
    assert (
        format_relative_time(datetime(2025, 5, 30, 12, tzinfo=UTC), locale="en", now=now)
        == "2 days ago"
    )


def test_plural_category_uses_cldr() -> None:
    assert plural_category(1, locale="en") == "one"
    assert plural_category(5, locale="en") == "other"
    assert plural_category(0, locale="fr") == "one"
    assert plural_category(1, locale="ja") == "other"


def test_supported_locale_falls_back_to_english() -> None:
    assert supported_locale("de") == "de"
    assert supported_locale("pt-BR") == "pt_BR"
    assert supported_locale("xx") == "en"
    assert supported_locale("en-XA") == "en"
    assert supported_locale(None) == "en"


def test_first_weekday_and_direction() -> None:
    assert first_weekday("en") == 0
    assert first_weekday("xx") == 0
    assert text_direction("de") == "ltr"
    assert text_direction("ar-XB") == "rtl"
    assert text_direction("xx") == "ltr"


def test_render_context_formats_for_a_tenant() -> None:
    ctx = RenderContext(language="de", time_zone="Europe/Vienna")
    assert ctx.number(1234.5) == "1.234,5"
    assert "2025" in ctx.date("2025-01-12")
    assert "a" in ctx.lst(["a", "b"])
    assert ctx.message("shell.nav.home") == "Start"
