"""The one place that knows in which time zone somebody reads and writes (issue #538).

What is stored never depends on it: a point in time is UTC, a date without a
time is a day and stays that day everywhere. The zone decides how a point in
time is shown, which day "today" is, and what a time without an offset means.

A person's zone is the first of these that is set: their profile, their company
(the default company, else the tenant's first), their browser. Work without a
person, such as a schedule, takes the company's. Without any of them it is UTC.
A stored name that is no zone counts as not set.

What is **deleted or locked for good** at the end of a day asks nobody's zone: it
waits until that day is over everywhere (:func:`earliest_today`).

The API sets the zone for each request and the worker for each transaction, so
code below them only asks: :func:`today`, :func:`local_now`, :func:`localize`.
A job that somebody asked for runs in :func:`use_time_zone` with the zone that
:func:`person_time_zone` finds for them.

**When the clocks change** an hour is missing or comes twice. A time in the
missing hour is moved on by the length of the gap (02:30 becomes 03:30), one in
the doubled hour is the first of the two. A text that names its offset always
means exactly that. ``packages/engine-web/src/moments.ts`` does the same.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, date, datetime, time, timedelta
from functools import lru_cache
from typing import TYPE_CHECKING, Final, Literal
from uuid import UUID
from zoneinfo import ZoneInfo, available_timezones

from babel.core import get_global

if TYPE_CHECKING:
    from erp_core.db import EngineConnection

__all__ = [
    "ZONES_SQL",
    "clock_change",
    "current_zone",
    "earliest_today",
    "find_time_zone",
    "first_time_zone",
    "in_zone",
    "iso_text",
    "local_now",
    "localize",
    "offset_note",
    "person_time_zone",
    "read_moment",
    "set_time_zone",
    "short_text",
    "start_of_day",
    "time_zone_problem",
    "today",
    "use_browser_time_zone",
    "use_time_zone",
]

_UTC: Final = ZoneInfo("UTC")

#: The names set for a person and for their company, for :func:`first_time_zone`.
#: ``t`` is the ``core.tenant`` row and ``tm`` the person's ``core.tenant_member``
#: row, if any.
ZONES_SQL: Final = (
    "ARRAY[tm.time_zone, (SELECT company.time_zone FROM core.company company"
    " WHERE company.tenant_id = t.id AND company.deleted_at IS NULL"
    " ORDER BY company.id = tm.default_company_id DESC NULLS LAST,"
    " company.created_at, company.id LIMIT 1)]"
)

#: Names of zones that are abbreviations too. Postgres reads them as those, without
#: summer time, so its days would begin an hour late for half of the year.
_ABBREVIATIONS: Final = frozenset({"CET", "EET", "MET", "WET"})
#: The last place on earth where a day ends: twelve hours behind UTC.
_LAST_PLACE: Final = timedelta(hours=-12)

#: The zone of the person, else of the company, for the running work.
_zone: ContextVar[ZoneInfo | None] = ContextVar("time_zone", default=None)
#: What the browser of the running request says.
_browser_zone: ContextVar[ZoneInfo | None] = ContextVar("browser_time_zone", default=None)


# ---------------------------------------------------------------------------
# Which zone
# ---------------------------------------------------------------------------
@lru_cache(maxsize=1)
def _known_names() -> frozenset[str]:
    # "Factory" and "localtime" say nothing about where somebody is.
    return frozenset(available_timezones() - {"Factory", "localtime"} - _ABBREVIATIONS)


@lru_cache(maxsize=1)
def _aliases() -> dict[str, str]:
    return dict(get_global("zone_aliases"))


def find_time_zone(name: str | None) -> ZoneInfo | None:
    """The zone of an IANA name such as ``Europe/Budapest``, or ``None``.

    An old name (``Europe/Kiev``), which browsers still send, is found as well. For
    an abbreviation such as ``CET`` it is a city with that time.
    """
    if not name:
        return None
    for known in (name, _aliases().get(name)):
        if known in _known_names():
            return ZoneInfo(known)
    return None


def first_time_zone(names: Iterable[str | None]) -> str | None:
    """The first of ``names`` that is a zone; the others count as not set."""
    return next((zone.key for name in names if (zone := find_time_zone(name))), None)


def time_zone_problem(name: str) -> tuple[str, str] | None:
    """Why ``name`` can't be set for a person or a company: ``(code, message)``."""
    if name in _ABBREVIATIONS:
        return (
            "abbreviated_time_zone",
            "is an abbreviation without summer time; name a city, for example Europe/Budapest",
        )
    if find_time_zone(name) is None:
        return (
            "invalid_time_zone",
            "must be the name of a time zone (for example Europe/Budapest)",
        )
    return None


def current_zone() -> ZoneInfo:
    """The zone of whoever the running work is for."""
    return _zone.get() or _browser_zone.get() or _UTC


def set_time_zone(name: str | None) -> None:
    """Use the zone ``name`` for the rest of the running request.

    Without one, the browser's is used.
    """
    _zone.set(find_time_zone(name))


@contextmanager
def use_time_zone(name: str | None) -> Iterator[None]:
    """Run the block in the zone ``name``; an unknown name changes nothing."""
    token = _zone.set(find_time_zone(name) or _zone.get())
    try:
        yield
    finally:
        _zone.reset(token)


@contextmanager
def use_browser_time_zone(name: str | None) -> Iterator[None]:
    """Run a request whose browser says that it is in the zone ``name``."""
    zone, browser = _zone.set(None), _browser_zone.set(find_time_zone(name))
    try:
        yield
    finally:
        _browser_zone.reset(browser)
        _zone.reset(zone)


async def person_time_zone(
    connection: EngineConnection, *, tenant_id: UUID, user_id: UUID | None
) -> str | None:
    """The zone set for a person or their company; without a person, the company's."""
    names = await connection.fetchval(
        "SELECT " + ZONES_SQL + " FROM core.tenant t"  # noqa: S608 a constant condition
        " LEFT JOIN core.tenant_member tm ON tm.tenant_id = t.id AND tm.user_id = $2"
        " WHERE t.id = $1",
        tenant_id,
        user_id,
    )
    return first_time_zone(names or ())


# ---------------------------------------------------------------------------
# Days and times in it
# ---------------------------------------------------------------------------
def local_now() -> datetime:
    """Now, as the clock of the current zone shows it."""
    return datetime.now(UTC).astimezone(current_zone())


def today() -> date:
    """The day it is in the current zone."""
    return local_now().date()


def earliest_today() -> date:
    """The day it still is somewhere on earth, whatever the current zone is.

    For what is deleted or locked for good after a day: an earlier day than this one
    is over everywhere, so no setting, wrong or changed later, can end it too soon.
    """
    return (datetime.now(UTC) + _LAST_PLACE).date()


def clock_change(moment: datetime) -> Literal["skipped", "repeated"] | None:
    """Whether the current zone leaves out the time ``moment``, or has it twice.

    One that names its offset is neither.
    """
    if moment.tzinfo is not None:
        return None
    first, second = (moment.replace(tzinfo=current_zone(), fold=fold) for fold in (0, 1))
    before, after = first.utcoffset(), second.utcoffset()
    if before is None or after is None or before == after:
        return None
    return "repeated" if before > after else "skipped"


def localize(moment: datetime) -> datetime:
    """``moment`` in UTC. Without an offset it is a time of the current zone.

    A ``ValueError`` means that it is before the first or after the last year.
    """
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=current_zone())
    try:
        return moment.astimezone(UTC)
    except OverflowError as exc:
        raise ValueError("the time is out of range") from exc


def in_zone(moment: datetime, time_zone: str | None = None) -> datetime:
    """``moment`` on the clock of ``time_zone``, else of the current zone.

    One without an offset is UTC, as it is stored. The last hours of the year
    9999, which some systems write for "never", have no local time and stay UTC.
    """
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    try:
        return moment.astimezone(ZoneInfo(time_zone) if time_zone else current_zone())
    except OverflowError:
        return moment.astimezone(UTC)


def iso_text(moment: datetime | str) -> str:
    """``2026-12-27T10:00:00+01:00``: the clock of the current zone, and its offset.

    For files. Whoever reads the text back gets the same point in time. A field
    that an administrator added keeps its value as text; one that is no point in
    time stays as it is.
    """
    if isinstance(moment, str):
        try:
            return in_zone(datetime.fromisoformat(moment)).isoformat()
        except ValueError:
            return moment
    return in_zone(moment).isoformat()


def short_text(moment: datetime) -> str:
    """``2026-12-27 10:00`` on the clock of the current zone, for a person."""
    local = in_zone(moment)
    return f"{local:%Y-%m-%d %H:%M}{offset_note(local)}"


def offset_note(moment: datetime) -> str:
    """`` (UTC+2)`` for a time that its day has twice, else nothing.

    ``moment`` is a time of a zone, as :func:`local_now` returns it. Shown behind
    a time, the note tells the two apart.
    """
    offset = moment.utcoffset()
    if offset is None or moment.replace(fold=1 - moment.fold).utcoffset() == offset:
        return ""
    minutes = int(offset.total_seconds()) // 60
    hours, rest = divmod(abs(minutes), 60)
    return f" (UTC{'-' if minutes < 0 else '+'}{hours}{f':{rest:02}' if rest else ''})"


def read_moment(text: str) -> datetime:
    """The point in time that an ISO text names, in UTC (:func:`localize`).

    A day alone is its beginning. Another text is a ``ValueError``.
    """
    text = text.strip()
    try:
        day = date.fromisoformat(text)
    except ValueError:
        return localize(datetime.fromisoformat(text))
    return start_of_day(day)


def start_of_day(day: date) -> datetime:
    """When ``day`` begins in the current zone, in UTC.

    Where the clocks change at midnight, that can be one o'clock.
    """
    return localize(datetime.combine(day, time()))
