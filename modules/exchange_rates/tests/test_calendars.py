"""Which day's rates should be out, in the bank's own time zone."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest
from erp_exchange_rates.calendars import easter_sunday, expected_day
from erp_exchange_rates.providers import PROVIDERS


def _utc(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


@pytest.mark.parametrize(
    ("provider", "now", "expected"),
    [
        # The ECB publishes at 16:00 Central European Time: 15:15 UTC in winter ...
        ("ECB", "2026-12-23T15:14", date(2026, 12, 22)),
        ("ECB", "2026-12-23T15:15", date(2026, 12, 23)),
        # ... and an hour earlier on the UTC clock in summer.
        ("ECB", "2026-07-15T14:14", date(2026, 7, 14)),
        ("ECB", "2026-07-15T14:15", date(2026, 7, 15)),
        ("MNB", "2026-12-23T10:14", date(2026, 12, 22)),
        ("MNB", "2026-12-23T10:15", date(2026, 12, 23)),
        # Shortly after midnight in Budapest it is still yesterday in UTC.
        ("MNB", "2026-12-22T23:30", date(2026, 12, 22)),
        # Weekend: Friday's rates stay the newest until Monday's are out.
        ("ECB", "2026-12-19T20:00", date(2026, 12, 18)),
        ("ECB", "2026-12-21T09:00", date(2026, 12, 18)),
        # 24 December is a holiday in Hungary, not for the ECB; then comes a weekend.
        ("MNB", "2026-12-27T12:00", date(2026, 12, 23)),
        ("ECB", "2026-12-27T12:00", date(2026, 12, 24)),
        # Good Friday and Easter Monday 2027 close both banks.
        ("ECB", "2027-03-29T18:00", date(2027, 3, 25)),
        ("MNB", "2027-03-29T18:00", date(2027, 3, 25)),
        # Whit Monday only the Hungarian one.
        ("MNB", "2027-05-17T18:00", date(2027, 5, 14)),
        ("ECB", "2027-05-17T18:00", date(2027, 5, 17)),
    ],
)
def test_expected_day(provider: str, now: str, expected: date) -> None:
    assert expected_day(PROVIDERS[provider], _utc(now)) == expected


@pytest.mark.parametrize(
    "easter",
    [
        date(1954, 4, 18),
        date(1981, 4, 19),
        date(2008, 3, 23),
        date(2024, 3, 31),
        date(2027, 3, 28),
        date(2038, 4, 25),
        date(2049, 4, 18),
    ],
)
def test_easter(easter: date) -> None:
    assert easter_sunday(easter.year) == easter
