"""Server-side locale formatting (issue #254 §7): dates, numbers, currency.

CLDR-based via Babel (BSD-3, pure Python, no system libraries): the same
locale data ``Intl`` uses on the web, so server-rendered exports and
reports format like the UI. The web side calls ``Intl.DateTimeFormat`` /
``Intl.NumberFormat`` / ``Intl.ListFormat`` with the same option mapping
documented per function. Callers pass the resolved render language plus
the tenant/user defaults (time zone); nothing here assumes one tenant.
"""

from __future__ import annotations

import contextlib
import importlib.resources
import json
import re
from datetime import UTC, date, datetime, time
from decimal import Decimal, InvalidOperation
from typing import Any, Final, cast
from zoneinfo import ZoneInfo

from babel import Locale
from babel.core import UnknownLocaleError
from babel.dates import format_date as _babel_date
from babel.dates import format_skeleton as _babel_skeleton
from babel.dates import format_time as _babel_time
from babel.lists import format_list as _babel_list
from babel.numbers import (
    format_currency as _babel_currency,
)
from babel.numbers import (
    format_decimal as _babel_decimal,
)
from babel.numbers import (
    format_percent as _babel_percent,
)
from babel.numbers import get_currency_precision

from erp_core.i18n.registry import DEFAULT_LANGUAGE, canonical_tag
from erp_core.time_zones import current_zone, offset_note

__all__ = [
    "RenderContext",
    "decimal_places",
    "first_weekday",
    "format_currency",
    "format_date",
    "format_datetime",
    "format_integer",
    "format_list",
    "format_month",
    "format_number",
    "format_percent",
    "format_relative_time",
    "format_time",
    "plural_category",
    "supported_locale",
    "text_direction",
]


def supported_locale(locale: str | None) -> str:
    """Map a language tag onto a Babel locale, falling back to English.

    ``pt-BR`` → ``pt_BR``; unknown tags (and the pseudo-locales, which
    have no CLDR data) map to ``en`` so formatting never raises.
    """
    if not locale:
        return "en"
    tag = canonical_tag(locale)
    if tag in ("en-XA", "ar-XB"):
        return "en"
    candidate = tag.replace("-", "_")
    try:
        Locale.parse(candidate)
        return candidate
    except (UnknownLocaleError, ValueError):
        base = candidate.split("_")[0]
        try:
            Locale.parse(base)
            return base
        except (UnknownLocaleError, ValueError):
            return "en"


def plural_category(value: float, *, locale: str, ordinal: bool = False) -> str:
    """CLDR plural category (``one``/``other``/...) for a number.

    Backs ``{n, plural}``/``{n, selectordinal}``; unknown locales behave
    as English rather than raising.
    """
    babel_locale = supported_locale(locale)
    parsed = Locale.parse(babel_locale)
    try:
        if ordinal:
            return str(parsed.ordinal_form(int(value)))
        return str(parsed.plural_form(int(value) if float(value).is_integer() else value))
    except (ValueError, AttributeError):
        return "other"


def _coerce_datetime(value: Any) -> datetime | date:
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        text = value.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        with contextlib.suppress(ValueError):
            return date.fromisoformat(text)  # a day, which no zone moves
        try:
            return datetime.fromisoformat(text)
        except ValueError:
            raise ValueError(f"cannot format {value!r} as a date") from None
    raise ValueError(f"cannot format {value!r} as a date")


def _in_zone(moment: datetime, time_zone: str | None) -> datetime:
    """``moment`` in ``time_zone``, else in the reader's; one without an offset is UTC."""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(ZoneInfo(time_zone) if time_zone else current_zone())


def format_date(value: Any, *, locale: str, style: str = "medium") -> str:
    """Format a date (``Intl.DateTimeFormat(locale, {dateStyle: style})``).

    Of a point in time it is the day in the reader's zone.
    """
    moment = _coerce_datetime(value)
    if isinstance(moment, datetime) and moment.tzinfo is not None:
        moment = _in_zone(moment, None)
    return _babel_date(moment, format=style, locale=supported_locale(locale))


def format_month(value: Any, *, locale: str) -> str:
    """A month of a year (``Intl`` with ``{month: "short", year: "numeric"}``)."""
    return _babel_skeleton("yMMM", _coerce_datetime(value), locale=supported_locale(locale))


def format_time(value: Any, *, locale: str, style: str = "short") -> str:
    """Format a time of day (``Intl`` ``timeStyle``)."""
    moment: datetime
    if isinstance(value, time) and not isinstance(value, datetime):
        moment = datetime.combine(date.today(), value)
    elif isinstance(value, str) and ":" in value and "T" not in value and "-" not in value:
        try:
            moment = datetime.combine(date.today(), time.fromisoformat(value.strip()))
        except ValueError:
            coerced = _coerce_datetime(value)
            moment = (
                _in_zone(coerced, None)
                if isinstance(coerced, datetime)
                else datetime.combine(coerced, time.min)
            )
    else:
        coerced = _coerce_datetime(value)
        moment = (
            _in_zone(coerced, None)
            if isinstance(coerced, datetime)
            else datetime.combine(coerced, time.min)
        )
    return _babel_time(moment, format=style, locale=supported_locale(locale))


def format_datetime(
    value: Any, *, locale: str, style: str = "medium", time_zone: str | None = None
) -> str:
    """Format a point in time (``Intl`` ``dateStyle``+``timeStyle``).

    It is shown in the reader's zone (:mod:`erp_core.time_zones`) unless
    ``time_zone`` names another. A time that comes twice says its offset.
    """
    moment = _coerce_datetime(value)
    if isinstance(moment, datetime):
        moment = _in_zone(moment, time_zone)
    else:
        moment = datetime.combine(moment, time.min)
    return (
        f"{_babel_date(moment, format=style, locale=supported_locale(locale))}, "
        f"{_babel_time(moment, format='short', locale=supported_locale(locale))}"
        f"{offset_note(moment)}"
    )


def _number(value: Any, *, name: str) -> float | Decimal:
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a number")
    if isinstance(value, (int, float, Decimal)):
        return value
    if isinstance(value, str):
        # Not a float: that loses the last digits of a large amount.
        try:
            return Decimal(value)
        except InvalidOperation:
            raise ValueError(f"{name} must be a number") from None
    raise ValueError(f"{name} must be a number")


def decimal_places(value: Any) -> int:
    """How many decimals ``value`` needs to show every digit it has (``12.50`` needs one)."""
    exponent = Decimal(str(value)).normalize().as_tuple().exponent
    return max(0, -exponent) if isinstance(exponent, int) else 0


def format_number(value: Any, *, locale: str, decimals: int | None = None) -> str:
    """Group-aware decimal (``decimals`` pins the scale when given)."""
    number = _number(value, name="value")
    if decimals is None:
        return _babel_decimal(number, locale=supported_locale(locale))
    places = max(0, int(decimals))
    pattern = "#,##0" + ("" if places == 0 else "." + ("0" * places))
    return _babel_decimal(
        number, format=pattern, locale=supported_locale(locale), decimal_quantization=False
    )


def format_integer(value: Any, *, locale: str) -> str:
    """Grouped integer (``{n, number, integer}``)."""
    number = _number(value, name="value")
    return _babel_decimal(int(number), format="#,##0", locale=supported_locale(locale))


#: Shared currency-override table (display/storage places), read by Babel
#: here and by the TypeScript formatters. ISO precision covers all others.
def _currency_overrides() -> dict[str, dict[str, int]]:
    text = (
        importlib.resources.files("erp_core.i18n")
        .joinpath("currency_places.json")
        .read_text(encoding="utf-8")
    )
    parsed = json.loads(text)
    return {
        str(code): {str(key): int(value) for key, value in entry.items()}
        for code, entry in parsed.items()
        if isinstance(entry, dict)
    }


CURRENCY_OVERRIDES: Final[dict[str, dict[str, int]]] = _currency_overrides()
CURRENCY_DISPLAY_PLACES: Final[dict[str, int]] = {
    code: entry["display"] for code, entry in CURRENCY_OVERRIDES.items() if "display" in entry
}
CURRENCY_STORAGE_PLACES: Final[dict[str, int]] = {
    code: entry["storage"] for code, entry in CURRENCY_OVERRIDES.items() if "storage" in entry
}


def _currency_pattern(locale: str, places: int) -> str:
    """Locale currency pattern with ``places`` fraction digits."""
    parsed = Locale.parse(supported_locale(locale))
    pattern = str(parsed.currency_formats["standard"].pattern)
    replacement = "" if places == 0 else "." + ("0" * places)
    return re.sub(r"\.0+", replacement, pattern, count=1)


def format_currency(
    value: Any, currency: str, *, locale: str, display: str = "symbol", exact: bool = False
) -> str:
    """Money amount (``Intl.NumberFormat(locale, {style: "currency"})``).

    Uses CLDR's display scale, not always ISO's storage scale: HUF keeps
    two minor units in the database but renders as whole forint. ``display``
    is accepted for call-site compatibility; ``"code"`` uses the ISO code
    as the currency affix. ``exact`` never rounds: a unit price of 0.0035
    keeps its four decimals.
    """
    code = currency.upper()
    number = _number(value, name="value")
    stored_places = CURRENCY_STORAGE_PLACES.get(code, get_currency_precision(code))
    display_places = CURRENCY_DISPLAY_PLACES.get(code, stored_places)
    integral = Decimal(str(number)) == Decimal(str(number)).to_integral_value()
    # Never hide stored fillér: a whole amount may drop trailing zeros, a
    # fractional one keeps the currency's full storage scale.
    places = display_places if integral else stored_places
    if exact:
        places = max(places, decimal_places(number))
    pattern = _currency_pattern(locale, places)
    if display == "code":
        pattern = pattern.replace("¤", "¤¤")
    return _babel_currency(
        number,
        code,
        format=pattern,
        locale=supported_locale(locale),
        currency_digits=False,
    )


def format_percent(value: Any, *, locale: str) -> str:
    """Percent (``Intl.NumberFormat(locale, {style: "percent"})``)."""
    return _babel_percent(_number(value, name="value"), locale=supported_locale(locale))


def format_list(items: list[str], *, locale: str, style: str = "standard") -> str:
    """Join names (``Intl.ListFormat(locale, {style, type: "conjunction"})``)."""
    return str(_babel_list(list(items), style=cast("Any", style), locale=supported_locale(locale)))


def format_relative_time(value: datetime, *, locale: str, now: datetime | None = None) -> str:
    """Short relative time (``Intl.RelativeTimeFormat`` ``auto`` numeric).

    Picks the largest fitting unit (year/month/week/day/hour/minute,
    else seconds) so server timelines read like the UI's.
    """
    from babel.dates import format_timedelta

    reference = now or datetime.now(tz=value.tzinfo)
    delta = reference - value if reference >= value else value - reference
    past = reference >= value
    seconds = int(delta.total_seconds())
    if seconds < 60:
        unit = "second"
    elif seconds < 3600:
        unit = "minute"
    elif seconds < 86400:
        unit = "hour"
    elif seconds < 7 * 86400:
        unit = "day"
    elif seconds < 30 * 86400:
        unit = "week"
    elif seconds < 365 * 86400:
        unit = "month"
    else:
        unit = "year"
    words = format_timedelta(
        delta,
        granularity=cast("Any", unit),
        locale=supported_locale(locale),
        add_direction=not past,
    )
    if past:
        # ``format_timedelta`` with ``add_direction`` only phrases the
        # future; past phrasing is a catalog message so translators own it.
        from erp_core.i18n.catalog import translate

        return translate(
            "format.relative_past", language=locale, args={"when": words}, default=words
        )
    return words


def first_weekday(locale: str) -> int:
    """First day of the week from CLDR (0 = Monday, 6 = Sunday)."""
    try:
        return int(Locale.parse(supported_locale(locale)).first_week_day)
    except (UnknownLocaleError, ValueError, TypeError):
        return 0


def text_direction(locale: str) -> str:
    """``ltr`` or ``rtl`` for a language (pseudo ``ar-XB`` is RTL)."""
    from erp_core.i18n.registry import find_language

    entry = find_language(locale)
    if entry is not None:
        return entry.direction
    return "ltr"


class RenderContext:
    """Language + tenant defaults for server-side rendering (issue #254 §7).

    The printing module (separate ticket) renders a document in a chosen
    language through this context: ``language`` selects catalogs, formats
    and plural rules, while ``time_zone`` anchors timestamps (default: the
    reader's, :mod:`erp_core.time_zones`). Nothing is
    global — one context per render, so tenants never leak into each other.
    """

    def __init__(self, language: str = DEFAULT_LANGUAGE, time_zone: str | None = None) -> None:
        self.language = canonical_tag(language) if language else DEFAULT_LANGUAGE
        self.time_zone = time_zone

    def date(self, value: Any, style: str = "medium") -> str:
        """Format a date or datetime for the current locale."""
        moment = _coerce_datetime(value)
        if isinstance(moment, datetime):
            moment = _in_zone(moment, self.time_zone)
        return _babel_date(moment, format=style, locale=supported_locale(self.language))

    def number(self, value: Any) -> str:
        """Format a number for the current locale."""
        return format_number(value, locale=self.language)

    def currency(self, value: Any, currency: str) -> str:
        """Format an amount in ``currency`` for the current locale."""
        return format_currency(value, currency, locale=self.language)

    def lst(self, items: list[str]) -> str:
        """Join items into a locale-aware list."""
        return format_list(items, locale=self.language)

    def message(self, key: str, args: dict[str, Any] | None = None) -> str:
        """Translate ``key`` with ``args`` for the current locale."""
        from erp_core.i18n.catalog import translate

        return translate(key, language=self.language, args=args)


#: Default render context (English) for call sites without a tenant.
DEFAULT_CONTEXT: Final = RenderContext()
