"""One place decides the time zone, and what it does with days and times (issue #538)."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest
from erp_core import time_zones
from erp_core.time_zones import (
    current_zone,
    find_time_zone,
    localize,
    read_moment,
    set_time_zone,
    start_of_day,
    use_browser_time_zone,
    use_time_zone,
)


@pytest.mark.parametrize("name", [None, "", "Mars/Olympus", "../etc/passwd", "Factory", "CEST"])
def test_a_name_that_is_no_zone_is_not_found(name: str | None) -> None:
    assert find_time_zone(name) is None


def test_an_old_name_is_found() -> None:
    zone = find_time_zone("Asia/Calcutta")
    assert zone is not None
    assert datetime(2026, 1, 1, tzinfo=zone).utcoffset() is not None


def test_a_setting_wins_over_the_browser_and_utc_is_the_last() -> None:
    assert current_zone().key == "UTC"
    with use_browser_time_zone("Asia/Kolkata"):
        assert current_zone().key == "Asia/Kolkata"
        set_time_zone("Europe/Budapest")
        assert current_zone().key == "Europe/Budapest"
        set_time_zone(None)
        assert current_zone().key == "Asia/Kolkata"
        set_time_zone("Europe/Budapest")
    assert current_zone().key == "UTC"


def test_an_unknown_name_keeps_the_zone() -> None:
    with use_time_zone("Europe/Budapest"), use_time_zone(None):
        assert current_zone().key == "Europe/Budapest"


@pytest.mark.parametrize(
    ("zone", "day"),
    [("Europe/Budapest", date(2027, 1, 1)), ("America/New_York", date(2026, 12, 31))],
)
def test_today_is_the_day_in_the_zone(
    monkeypatch: pytest.MonkeyPatch, zone: str, day: date
) -> None:
    class Clock(datetime):
        @classmethod
        def now(cls, tz: object = None) -> datetime:
            return datetime(2026, 12, 31, 23, 30, tzinfo=UTC)

    monkeypatch.setattr(time_zones, "datetime", Clock)
    with use_time_zone(zone):
        assert time_zones.today() == day


@pytest.mark.parametrize(
    ("zone", "text", "utc"),
    [
        ("Europe/Budapest", "2026-07-01T10:00", "2026-07-01T08:00"),
        ("Europe/Budapest", "2026-12-01 10:00:30", "2026-12-01T09:00:30"),
        # 02:00 to 03:00 is missing.
        ("Europe/Budapest", "2026-03-29T01:59", "2026-03-29T00:59"),
        ("Europe/Budapest", "2026-03-29T02:30", "2026-03-29T01:30"),
        ("Europe/Budapest", "2026-03-29T03:30", "2026-03-29T01:30"),
        # 02:00 to 03:00 comes twice.
        ("Europe/Budapest", "2026-10-25T02:30", "2026-10-25T00:30"),
        ("Europe/Budapest", "2026-10-25T02:30+01:00", "2026-10-25T01:30"),
        ("Europe/Budapest", "2026-10-25T03:00", "2026-10-25T02:00"),
        # Half an hour off, and an hour of change.
        ("Australia/Adelaide", "2026-07-01T10:00", "2026-07-01T00:30"),
        ("Australia/Adelaide", "2026-10-04T02:30", "2026-10-03T17:00"),
        ("Australia/Adelaide", "2026-04-05T02:30", "2026-04-04T16:00"),
        ("Australia/Adelaide", "2026-04-05T02:30+09:30", "2026-04-04T17:00"),
        # Its clocks change by half an hour.
        ("Australia/Lord_Howe", "2026-10-04T02:15", "2026-10-03T15:45"),
        ("Australia/Lord_Howe", "2026-04-05T01:45", "2026-04-04T14:45"),
        ("Asia/Kolkata", "2026-07-01", "2026-06-30T18:30"),
        ("Asia/Kolkata", "2026-07-01T10:00Z", "2026-07-01T10:00"),
    ],
)
def test_a_time_without_an_offset_is_one_of_the_zone(zone: str, text: str, utc: str) -> None:
    with use_time_zone(zone):
        assert read_moment(text) == datetime.fromisoformat(utc).replace(tzinfo=UTC)


def test_a_day_begins_when_its_first_hour_exists() -> None:
    with use_time_zone("Africa/Cairo"):  # 00:00 becomes 01:00
        assert start_of_day(date(2026, 4, 24)) == datetime(2026, 4, 23, 22, tzinfo=UTC)


@pytest.mark.parametrize("text", ["", "tomorrow", "2026-02-30", "2026-07-01T25:00"])
def test_another_text_is_refused(text: str) -> None:
    with pytest.raises(ValueError, match=r".+"):
        read_moment(text)


def test_the_first_and_the_last_day_are_refused_not_moved() -> None:
    with use_time_zone("Europe/Budapest"), pytest.raises(ValueError, match="out of range"):
        localize(datetime(1, 1, 1))  # noqa: DTZ001 without an offset on purpose
