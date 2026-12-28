"""One place decides the time zone, and what it does with days and times (issue #538)."""

from __future__ import annotations

from datetime import UTC, date, datetime, tzinfo

import pytest
from erp_core import time_zones
from erp_core.expressions import evaluate
from erp_core.metadata.workflows import evaluate_transition_condition
from erp_core.naming import render_series
from erp_core.time_zones import (
    clock_change,
    current_zone,
    earliest_today,
    find_time_zone,
    first_time_zone,
    in_zone,
    iso_text,
    localize,
    offset_note,
    read_moment,
    set_time_zone,
    short_text,
    start_of_day,
    time_zone_problem,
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


@pytest.mark.parametrize("name", ["CET", "EET", "MET", "WET"])
def test_an_abbreviation_can_t_be_set_and_is_a_city_in_a_browser(name: str) -> None:
    """Postgres reads it as an abbreviation: without summer time (review of #609)."""
    problem = time_zone_problem(name)
    assert problem is not None
    assert problem[0] == "abbreviated_time_zone"
    with use_browser_time_zone(name):
        zone = current_zone()
    assert "/" in zone.key
    summer, winter = (datetime(2026, month, 1, tzinfo=zone).utcoffset() for month in (7, 1))
    assert summer != winter


def test_a_real_name_has_no_problem_and_a_wrong_one_does() -> None:
    assert time_zone_problem("Europe/Budapest") is None
    assert time_zone_problem("UTC") is None
    problem = time_zone_problem("Mars/Olympus")
    assert problem is not None
    assert problem[0] == "invalid_time_zone"


def test_a_stored_name_that_is_no_zone_counts_as_not_set() -> None:
    assert first_time_zone(["Mars/Olympus", "Europe/Budapest"]) == "Europe/Budapest"
    assert first_time_zone([None, "Asia/Kolkata"]) == "Asia/Kolkata"
    assert first_time_zone(["Asia/Kolkata", "Europe/Budapest"]) == "Asia/Kolkata"
    assert first_time_zone([None, "Mars/Olympus"]) is None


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
        def now(cls, tz: tzinfo | None = None) -> Clock:
            return cls(2026, 12, 31, 23, 30, tzinfo=UTC)

    monkeypatch.setattr(time_zones, "datetime", Clock)
    with use_time_zone(zone):
        assert time_zones.today() == day
        assert evaluate("today()", {}) == day
        assert evaluate_transition_condition(f"today() == date('{day}')", doc={}) is True
        assert render_series("SO-.YYYY.MM.DD.-.###", 1) == f"SO-{day:%Y%m%d}-001"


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


@pytest.mark.parametrize(
    ("zone", "text", "change"),
    [
        ("Europe/Budapest", "2026-03-29T01:59", None),
        ("Europe/Budapest", "2026-03-29T02:00", "skipped"),
        ("Europe/Budapest", "2026-03-29T03:00", None),
        ("Europe/Budapest", "2026-10-25T02:30", "repeated"),
        ("Europe/Budapest", "2026-10-25T03:00", None),
        ("Europe/Budapest", "2026-10-25T02:30+01:00", None),
        ("America/New_York", "2026-10-25T02:30", None),
        ("America/New_York", "2026-11-01T01:30", "repeated"),
        ("Asia/Kolkata", "2026-03-29T02:30", None),
    ],
)
def test_a_time_can_be_skipped_or_repeated(zone: str, text: str, change: str | None) -> None:
    with use_time_zone(zone):
        assert clock_change(datetime.fromisoformat(text)) == change


@pytest.mark.parametrize("zone", ["Pacific/Kiritimati", "Pacific/Pago_Pago", None])
@pytest.mark.parametrize(
    ("clock", "day"),
    [
        (datetime(2031, 1, 1, 11, 59, tzinfo=UTC), date(2030, 12, 31)),
        (datetime(2031, 1, 1, 12, 0, tzinfo=UTC), date(2031, 1, 1)),
    ],
)
def test_a_day_is_over_when_it_is_over_everywhere(
    monkeypatch: pytest.MonkeyPatch, zone: str | None, clock: datetime, day: date
) -> None:
    class Clock(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> Clock:
            return cls.fromtimestamp(clock.timestamp(), tz)

    monkeypatch.setattr(time_zones, "datetime", Clock)
    with use_time_zone(zone):
        assert earliest_today() == day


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


@pytest.mark.parametrize(
    ("zone", "utc", "iso", "short"),
    [
        ("Europe/Budapest", "2026-07-01T08:00", "2026-07-01T10:00:00+02:00", "2026-07-01 10:00"),
        ("Asia/Kolkata", "2026-07-01T08:00", "2026-07-01T13:30:00+05:30", "2026-07-01 13:30"),
        # The hour that comes twice, both of them.
        (
            "Europe/Budapest",
            "2026-10-25T00:30",
            "2026-10-25T02:30:00+02:00",
            "2026-10-25 02:30 (UTC+2)",
        ),
        (
            "Europe/Budapest",
            "2026-10-25T01:30",
            "2026-10-25T02:30:00+01:00",
            "2026-10-25 02:30 (UTC+1)",
        ),
        (
            "Australia/Adelaide",
            "2026-04-04T16:00",
            "2026-04-05T02:30:00+10:30",
            "2026-04-05 02:30 (UTC+10:30)",
        ),
        (
            "Australia/Adelaide",
            "2026-04-04T17:00",
            "2026-04-05T02:30:00+09:30",
            "2026-04-05 02:30 (UTC+9:30)",
        ),
    ],
)
def test_a_point_in_time_as_text(zone: str, utc: str, iso: str, short: str) -> None:
    moment = datetime.fromisoformat(utc).replace(tzinfo=UTC)
    with use_time_zone(zone):
        assert iso_text(moment) == iso_text(f"{utc}:00+00:00") == iso_text(utc) == iso
        assert short_text(moment) == short
        assert read_moment(iso) == moment


def test_a_text_that_is_no_point_in_time_stays() -> None:
    assert iso_text("soon") == "soon"


def test_the_minutes_before_utc_are_counted_the_right_way() -> None:
    with use_time_zone("America/St_Johns"):
        assert offset_note(in_zone(datetime(2026, 11, 1, 3, 45, tzinfo=UTC))) == " (UTC-2:30)"


def test_the_end_of_time_is_shown_as_it_is() -> None:
    never = datetime(9999, 12, 31, 23, 59, tzinfo=UTC)
    with use_time_zone("Europe/Budapest"):
        assert iso_text(never) == "9999-12-31T23:59:00+00:00"
        assert short_text(never) == "9999-12-31 23:59"
