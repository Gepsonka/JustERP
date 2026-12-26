"""Publication days: which days a bank publishes rates for.

Only the regular holidays are listed. A one-off closing day (a bridge day,
for example) is simply a day whose rates never arrive: the fetch waits, the
last known rates stay in use and the next publication ends it.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from erp_exchange_rates.providers.base import Provider

__all__ = ["easter_sunday", "expected_day", "hungarian_holiday", "is_weekend", "target_holiday"]

_SATURDAY: Final = 5

#: Days the euro payment system (TARGET) is closed, and the ECB with it.
_TARGET_FIXED: Final = frozenset({(1, 1), (5, 1), (12, 25), (12, 26)})
_TARGET_EASTER: Final = frozenset({-2, 1})

#: Hungarian public holidays; the last one relative to Easter is Whit Monday.
_HUNGARIAN_FIXED: Final = frozenset(
    {
        (1, 1),
        (3, 15),
        (5, 1),
        (8, 20),
        (10, 23),
        (11, 1),
        (12, 24),
        (12, 25),
        (12, 26),
    }
)
_HUNGARIAN_EASTER: Final = frozenset({-2, 1, 50})


def easter_sunday(year: int) -> date:
    """Western Easter Sunday (the anonymous Gregorian algorithm)."""
    golden = year % 19
    century, rest = divmod(year, 100)
    leap_centuries, century_rest = divmod(century, 4)
    moon = (century - (century + 8) // 25 + 1) // 3
    epact = (19 * golden + century - leap_centuries - moon + 15) % 30
    leaps, year_rest = divmod(rest, 4)
    weekday = (32 + 2 * century_rest + 2 * leaps - epact - year_rest) % 7
    late = (golden + 11 * epact + 22 * weekday) // 451
    month, day = divmod(epact + weekday - 7 * late + 114, 31)
    return date(year, month, day + 1)


def is_weekend(day: date) -> bool:
    """Saturday or Sunday."""
    return day.weekday() >= _SATURDAY


def _holiday(day: date, fixed: frozenset[tuple[int, int]], easter: frozenset[int]) -> bool:
    return (day.month, day.day) in fixed or (day - easter_sunday(day.year)).days in easter


def target_holiday(day: date) -> bool:
    """A TARGET closing day: no ECB reference rates."""
    return _holiday(day, _TARGET_FIXED, _TARGET_EASTER)


def hungarian_holiday(day: date) -> bool:
    """A Hungarian public holiday: no MNB rates."""
    return _holiday(day, _HUNGARIAN_FIXED, _HUNGARIAN_EASTER)


def expected_day(provider: Provider, now: datetime) -> date:
    """The latest day whose rates ``provider`` should have published by ``now``."""
    local = now.astimezone(provider.timezone)
    day = local.date()
    if local.time() < time(provider.published_at.hour, provider.published_at.minute):
        day -= timedelta(days=1)
    while not provider.publishes_on(day):
        day -= timedelta(days=1)
    return day
