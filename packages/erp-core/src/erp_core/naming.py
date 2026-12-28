"""Naming series: patterns, per-tenant counters, and name allocation.

``ARCHITECTURE.md`` §20: document names come from a naming series such as
``SO-.YYYY.-.#####``. A series is a sequence of ``.``-separated parts (the
dots are separators and are never rendered); each part is one of:

- a counter run: ``#``, ``#####`` — the zero-padded sequence number
  (exactly one counter run per series);
- a date token: ``YYYY`` (2026), ``YY`` (26), ``MM`` (03), ``DD`` (07) —
  the person's day (:mod:`erp_core.time_zones`), and only when the whole part
  is the token, so literal text such as ``COMM-`` keeps rendering literally;
- a ``{field}`` reference to one of the document's own fields, which may
  sit inside a larger part (``SO-{customer}-.#####``);
- literal text — anything else, including SQL-looking characters, which are
  only ever bound as parameters, never interpolated into SQL.

The counter key is the series with the counter part removed and every date
and field token rendered, so ``SO-.YYYY.-.#####`` restarts at 1 every year
and ``INV-.YYYY.MM.-.####`` every month, per tenant.

Two allocation modes (§11 step 10, §24 "hot counters"):

- default: the counter is bumped in its own short transaction on a pooled
  connection, so concurrent creates never hold one row lock for the whole
  request. A request that later rolls back still burns its number (gaps).
- ``gap_free=True``: the counter row is bumped inside the request
  transaction (the row lock is held until commit), so a rolled-back
  document burns nothing — at the cost of serializing concurrent creates
  of that series.
"""

from __future__ import annotations

import asyncio
import functools
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final, Literal
from uuid import UUID

import asyncpg

from erp_core.data.connection import TenantConnection
from erp_core.data.writes import Increment, upsert, upsert_many
from erp_core.errors import IntegrationError, ValidationError
from erp_core.kernel.schema.writes import kernel_table
from erp_core.time_zones import local_now

__all__ = [
    "ALLOCATION_TIMEOUT_SECONDS",
    "MAX_COUNTER_WIDTH",
    "MAX_SERIES_LENGTH",
    "NamingRule",
    "SeriesPattern",
    "SeriesToken",
    "allocate_name",
    "allocate_names",
    "allocate_series_value",
    "can_share_counter",
    "counter_key",
    "is_fixed_series",
    "lock_counters",
    "parse_series",
    "render_series",
    "validate_naming_rule",
]

#: Longest series the parser accepts; names stay short identifiers.
MAX_SERIES_LENGTH: Final = 255

#: Widest counter run accepted (``last_value`` is a bigint; 20 digits can
#: never overflow it, and anything wider is a typo).
MAX_COUNTER_WIDTH: Final = 20

#: Backstop so a stuck counter allocation cannot hang a request (§24).
ALLOCATION_TIMEOUT_SECONDS: Final = 5.0

type TokenKind = Literal["literal", "year4", "year2", "month", "day", "counter", "field"]

_DATE_PARTS: Final[dict[str, TokenKind]] = {
    "YYYY": "year4",
    "YY": "year2",
    "MM": "month",
    "DD": "day",
}

_FIELD_NAME: Final = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,62}")

_NAMING_OPTIONS: Final = frozenset({"series", "gap_free"})


@dataclass(frozen=True, slots=True)
class SeriesToken:
    """One parsed piece of a series: literal text, a date token, the counter,
    or a ``{field}`` reference (``text`` holds the field name).
    """

    kind: TokenKind
    text: str = ""
    width: int = 0


@dataclass(frozen=True, slots=True)
class SeriesPattern:
    """A parsed series: immutable, shared via :func:`parse_series`."""

    source: str
    tokens: tuple[SeriesToken, ...]
    counter_width: int
    field_names: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class NamingRule:
    """A validated ``naming: {series, gap_free}`` rule with its pattern."""

    series: str
    gap_free: bool
    pattern: SeriesPattern


def _now() -> datetime:
    """Now on the clock of the person, whose day is also the document's default date."""
    return local_now()


def _parse_mixed_part(part: str, *, source: str, field_names: list[str]) -> list[SeriesToken]:
    """Split a literal part on ``{field}`` references (issue #27)."""
    tokens: list[SeriesToken] = []
    cursor = 0
    while True:
        opening = part.find("{", cursor)
        if opening == -1:
            if cursor < len(part):
                tokens.append(SeriesToken("literal", text=part[cursor:]))
            return tokens
        if opening > cursor:
            tokens.append(SeriesToken("literal", text=part[cursor:opening]))
        closing = part.find("}", opening + 1)
        if closing == -1:
            raise ValidationError(
                f"Invalid naming series {source!r}: {part!r} has an unclosed "
                "'{field}' reference (missing '}')"
            )
        raw = part[opening + 1 : closing]
        if "{" in raw:
            raise ValidationError(
                f"Invalid naming series {source!r}: nested '{{' in {part!r}; "
                "field references cannot nest"
            )
        if _FIELD_NAME.fullmatch(raw) is None:
            raise ValidationError(
                f"Invalid naming series {source!r}: {raw!r} is not a valid "
                "field name (use letters, digits, and underscores)"
            )
        tokens.append(SeriesToken("field", text=raw))
        field_names.append(raw)
        cursor = closing + 1


def _parse(source: str) -> SeriesPattern:
    """Parse one series; raises :class:`ValidationError` naming the problem."""
    if not isinstance(source, str) or not source.strip():
        raise ValidationError("Invalid naming series: series must be a non-empty string")
    if len(source) > MAX_SERIES_LENGTH:
        raise ValidationError(
            f"Invalid naming series {source[:32]!r}...: series is longer than "
            f"{MAX_SERIES_LENGTH} characters"
        )
    tokens: list[SeriesToken] = []
    field_names: list[str] = []
    counter_width = 0
    seen_counter = False
    for part in source.split("."):
        if not part:
            continue  # tolerate leading/trailing/doubled dots, as v0 did
        if set(part) == {"#"}:
            if seen_counter:
                raise ValidationError(
                    f"Invalid naming series {source!r}: only one counter ('#' run) is allowed"
                )
            if len(part) > MAX_COUNTER_WIDTH:
                raise ValidationError(
                    f"Invalid naming series {source!r}: counter run is wider than "
                    f"{MAX_COUNTER_WIDTH} digits"
                )
            tokens.append(SeriesToken("counter", width=len(part)))
            counter_width = len(part)
            seen_counter = True
            continue
        date_kind = _DATE_PARTS.get(part)
        if date_kind is not None:
            tokens.append(SeriesToken(date_kind))
            continue
        tokens.extend(_parse_mixed_part(part, source=source, field_names=field_names))
    if not seen_counter:
        raise ValidationError(
            f"Invalid naming series {source!r}: no counter ('#' run); "
            "a series must contain one run of '#'"
        )
    return SeriesPattern(
        source=source,
        tokens=tuple(tokens),
        counter_width=counter_width,
        field_names=tuple(field_names),
    )


parse_series = functools.lru_cache(maxsize=1024)(_parse)
"""Parse ``source`` once into a shared immutable :class:`SeriesPattern`."""


def can_share_counter(one: SeriesPattern, other: SeriesPattern) -> bool:
    """Whether two series can have the same counter key, so one takes the other's numbers.

    A date token stands for its digits and a ``{field}`` for any text.
    """
    return _overlap(tuple(_key_parts(one)), tuple(_key_parts(other)))


_DIGIT: Final = "any digit"
_ANYTHING: Final = "any text"
_DATE_WIDTHS: Final[dict[TokenKind, int]] = {"year4": 4, "year2": 2, "month": 2, "day": 2}


def _key_parts(pattern: SeriesPattern) -> Iterable[str]:
    for token in pattern.tokens:
        if token.kind == "literal":
            yield from token.text
        elif token.kind == "field":
            yield _ANYTHING
        elif token.kind != "counter":
            yield from [_DIGIT] * _DATE_WIDTHS[token.kind]


def _overlap(one: tuple[str, ...], other: tuple[str, ...]) -> bool:
    """Whether some text fits both; built up from the ends of the two."""
    # fits[j]: whether a text fits what is left of ``one`` and ``other[j:]``.
    fits = [False] * len(other) + [True]
    for j in reversed(range(len(other))):
        fits[j] = other[j] == _ANYTHING and fits[j + 1]
    for part in reversed(one):
        before = fits
        fits = [False] * len(other) + [part == _ANYTHING and before[-1]]
        for j in reversed(range(len(other))):
            if _ANYTHING in (part, other[j]):
                fits[j] = before[j] or fits[j + 1]
            else:
                fits[j] = _same_character(part, other[j]) and before[j + 1]
    return fits[0]


def _same_character(one: str, other: str) -> bool:
    if _DIGIT in (one, other):
        return all(part == _DIGIT or part.isdecimal() for part in (one, other))
    return one == other


def is_fixed_series(series: str) -> bool:
    """Check whether a naming series renders one constant name (issue #37).

    A fixed series carries no counter run, no date part and no ``{field}``
    reference — only literal text — so every allocation renders the same
    name. Singleton settings entities (``ARCHITECTURE.md`` §20) may only
    declare a fixed series: the document name never varies per tenant.
    """
    if not isinstance(series, str) or not series.strip():
        return False
    for part in series.split("."):
        if not part:
            continue
        if set(part) == {"#"}:
            return False
        if part in _DATE_PARTS:
            return False
        if "{" in part or "}" in part:
            return False
    return True


def validate_naming_rule(rule: Mapping[str, Any] | None, *, source: str) -> NamingRule:
    """Validate a ``naming: {series, gap_free}`` mapping (ARCH §7).

    Raises :class:`ValidationError` (mapped to HTTP 400) describing the
    problem; ``source`` names the entity or customization being validated so
    ``metadata compile --check`` reports where the bad series lives.
    """
    if (
        not isinstance(rule, Mapping)
        or not isinstance(rule.get("series"), str)
        or not rule["series"].strip()
    ):
        raise ValidationError(f"{source}: 'naming.series' must be a non-empty string")
    gap_free = rule.get("gap_free", False)
    if not isinstance(gap_free, bool):
        raise ValidationError(f"{source}: 'naming.gap_free' must be true or false")
    unknown = sorted(set(rule) - _NAMING_OPTIONS)
    if unknown:
        raise ValidationError(f"{source}: unknown naming option(s): {', '.join(unknown)}")
    series = rule["series"]
    try:
        pattern = parse_series(series)
    except ValidationError as exc:
        raise ValidationError(f"{source}: {exc}") from exc
    return NamingRule(series=series, gap_free=gap_free, pattern=pattern)


def _resolve_date(year: int | None, month: int | None, day: int | None) -> tuple[int, int, int]:
    """Fill missing date parts from the current day (§20)."""
    now = _now()
    resolved_year = year if year is not None else now.year
    resolved_month = month if month is not None else now.month
    resolved_day = day if day is not None else now.day
    if not 1 <= resolved_month <= 12:
        raise ValidationError(f"Invalid naming date: month {resolved_month!r} is out of range")
    if not 1 <= resolved_day <= 31:
        raise ValidationError(f"Invalid naming date: day {resolved_day!r} is out of range")
    if not 1 <= resolved_year <= 9999:
        raise ValidationError(f"Invalid naming date: year {resolved_year!r} is out of range")
    return resolved_year, resolved_month, resolved_day


def _render_field_value(*, source: str, name: str, fields: Mapping[str, Any] | None) -> str:
    """Render one ``{field}`` reference; unknown or empty fields are a 400."""
    if fields is None or name not in fields:
        raise ValidationError(
            f"Invalid naming series {source!r}: unknown field {name!r}; "
            "the series may only reference the document's own fields",
            field_errors=[{"field": name, "message": f"field {name!r} is not on this document"}],
        )
    value = fields[name]
    if value is None or (isinstance(value, str) and not value.strip()):
        raise ValidationError(
            f"Invalid naming series {source!r}: field {name!r} is empty; "
            "set a value before allocating a name",
            field_errors=[{"field": name, "message": f"field {name!r} must not be empty"}],
        )
    return str(value).strip() if isinstance(value, str) else str(value)


def _render_tokens(
    pattern: SeriesPattern,
    *,
    value: int | None,
    year: int,
    month: int,
    day: int,
    fields: Mapping[str, Any] | None,
) -> str:
    """Render a pattern; ``value=None`` skips the counter (the counter key)."""
    parts: list[str] = []
    for token in pattern.tokens:
        if token.kind == "literal":
            parts.append(token.text)
        elif token.kind == "year4":
            parts.append(f"{year:04d}")
        elif token.kind == "year2":
            parts.append(f"{year % 100:02d}")
        elif token.kind == "month":
            parts.append(f"{month:02d}")
        elif token.kind == "day":
            parts.append(f"{day:02d}")
        elif token.kind == "field":
            parts.append(_render_field_value(source=pattern.source, name=token.text, fields=fields))
        elif token.kind == "counter":
            if value is None:
                continue
            parts.append(f"{value:0{token.width}d}")
    return "".join(parts)


def render_series(
    series: str,
    value: int,
    *,
    year: int | None = None,
    month: int | None = None,
    day: int | None = None,
    fields: Mapping[str, Any] | None = None,
) -> str:
    """Render ``series`` with ``value`` in the counter slot (§6.5).

    Missing date parts default to the person's current date; ``fields`` supplies
    ``{field}`` values. Raises :class:`ValidationError` for a bad series, a
    negative value, or an unknown or empty field.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"Invalid naming series {series!r}: counter value must be an integer")
    if value < 0:
        raise ValidationError(
            f"Invalid naming series {series!r}: counter value must not be negative"
        )
    pattern = parse_series(series)
    resolved_year, resolved_month, resolved_day = _resolve_date(year, month, day)
    rendered = _render_tokens(
        pattern,
        value=value,
        year=resolved_year,
        month=resolved_month,
        day=resolved_day,
        fields=fields,
    )
    if not rendered:
        raise ValidationError(f"Invalid naming series {series!r}: renders to an empty name")
    return rendered


def counter_key(
    series: str,
    *,
    year: int | None = None,
    month: int | None = None,
    day: int | None = None,
    fields: Mapping[str, Any] | None = None,
) -> str:
    """The counter row key: the series with the counter removed and every
    date/field token rendered, so each period (and field value) counts from 1.
    """
    pattern = parse_series(series)
    resolved_year, resolved_month, resolved_day = _resolve_date(year, month, day)
    return _render_tokens(
        pattern,
        value=None,
        year=resolved_year,
        month=resolved_month,
        day=resolved_day,
        fields=fields,
    )


NAMING_COUNTER: Final = kernel_table("core.naming_counter")


async def allocate_series_value(
    connection: asyncpg.Connection | asyncpg.pool.PoolConnectionProxy,
    *,
    tenant_id: UUID,
    series_key: str,
    count: int = 1,
) -> int:
    """Atomically take the next ``count`` counter values; return the last one.

    One upsert creates the counter row and bumps it, returning the new
    ``last_value``. Runs inside whatever transaction the caller opened: on
    the request connection the lock is held until commit (gap-free); on a
    short separate transaction it commits immediately (gaps on rollback).
    """
    row = await upsert(
        connection,
        NAMING_COUNTER,
        {"series_key": series_key, "last_value": count},
        conflict=["series_key"],
        update={"last_value": Increment(count)},
        tenant_id=tenant_id,
    )
    if row is None:  # unreachable: an upsert that updates always yields a row
        raise IntegrationError(f"Naming allocation for {series_key!r} returned no counter row")
    return int(row["last_value"])


async def lock_counters(
    connection: asyncpg.Connection | asyncpg.pool.PoolConnectionProxy,
    *,
    tenant_id: UUID,
    series_keys: Iterable[str],
) -> None:
    """Lock the counters of gap-free series until the commit, taking no number.

    For a request that creates several documents (issue #502). One statement
    takes them in the order of their keys, so two requests cannot wait for
    each other's counters. A new counter starts at 0: no number taken yet.
    """
    await upsert_many(
        connection,
        NAMING_COUNTER,
        [{"series_key": key, "last_value": 0} for key in sorted(set(series_keys))],
        conflict=["series_key"],
        update={"last_value": Increment(0)},
        tenant_id=tenant_id,
    )


async def _allocate_in_request(
    connection: asyncpg.Connection | asyncpg.pool.PoolConnectionProxy,
    *,
    tenant_id: UUID,
    series_key: str,
    count: int = 1,
) -> int:
    """Bump the counter inside the request transaction (``gap_free``).

    The upsert takes the counter row lock and the request transaction holds
    it until commit, so concurrent creates of this series serialize and a
    rolled-back document burns no number.
    """
    return await allocate_series_value(
        connection, tenant_id=tenant_id, series_key=series_key, count=count
    )


async def _allocate_separate(
    *,
    tenant_id: UUID,
    series_key: str,
    pool: asyncpg.Pool | None,
    timeout_seconds: float,
    count: int = 1,
) -> int:
    """Bump the counter in its own short transaction on the dedicated pool.

    The dedicated naming pool (``erp_core.db.get_naming_pool``) keeps a
    request holding its own connection from ever starving the allocator.
    The separate connection is tenant-scoped like every engine connection
    (a :class:`~erp_core.data.TenantConnection`, so the counter statement
    must name this tenant). Only this statement holds the row lock, so
    concurrent creates never serialize on a lock held for the whole request;
    a request that later rolls back still burns its number (gaps allowed).
    """
    from erp_core.db import get_naming_pool

    resolved_pool = pool if pool is not None else await get_naming_pool()

    async def _run() -> int:
        async with resolved_pool.acquire() as connection, connection.transaction():
            return await allocate_series_value(
                TenantConnection(connection, tenant_id),
                tenant_id=tenant_id,
                series_key=series_key,
                count=count,
            )

    try:
        return await asyncio.wait_for(_run(), timeout_seconds)
    except TimeoutError as exc:
        raise IntegrationError(
            f"Naming allocation for {series_key!r} timed out after "
            f"{timeout_seconds:g}s; the series counter may be contended"
        ) from exc


async def allocate_name(
    connection: asyncpg.Connection | asyncpg.pool.PoolConnectionProxy | None = None,
    *,
    tenant_id: UUID,
    series: str,
    series_key: str | None = None,
    fields: Mapping[str, Any] | None = None,
    gap_free: bool = False,
    pool: asyncpg.Pool | None = None,
    now: datetime | None = None,
    timeout_seconds: float = ALLOCATION_TIMEOUT_SECONDS,
) -> str:
    """Allocate and render the next document name for ``series`` (§6.5).

    ``fields`` supplies ``{field}`` values from the document being created.
    ``gap_free=False`` (default) allocates on a separate pooled connection
    (``pool``, defaulting to the process pool); ``gap_free=True`` allocates
    on ``connection`` — the request transaction — which is required.
    """
    names = await allocate_names(
        connection,
        count=1,
        tenant_id=tenant_id,
        series=series,
        series_key=series_key,
        fields=fields,
        gap_free=gap_free,
        pool=pool,
        now=now,
        timeout_seconds=timeout_seconds,
    )
    return names[0]


async def allocate_names(
    connection: asyncpg.Connection | asyncpg.pool.PoolConnectionProxy | None = None,
    *,
    count: int,
    tenant_id: UUID,
    series: str,
    series_key: str | None = None,
    fields: Mapping[str, Any] | None = None,
    gap_free: bool = False,
    pool: asyncpg.Pool | None = None,
    now: datetime | None = None,
    timeout_seconds: float = ALLOCATION_TIMEOUT_SECONDS,
) -> list[str]:
    """:func:`allocate_name` for ``count`` documents at once, in one statement."""
    if count < 1:
        return []
    pattern = parse_series(series)
    moment = now if now is not None else _now()
    key = (
        series_key
        if series_key is not None
        else counter_key(
            series,
            year=moment.year,
            month=moment.month,
            day=moment.day,
            fields=fields,
        )
    )
    if gap_free:
        if connection is None:
            raise IntegrationError("gap_free naming needs the request transaction connection")
        last = await _allocate_in_request(
            connection, tenant_id=tenant_id, series_key=key, count=count
        )
    else:
        last = await _allocate_separate(
            tenant_id=tenant_id,
            series_key=key,
            pool=pool,
            timeout_seconds=timeout_seconds,
            count=count,
        )
    return [
        render_series(
            pattern.source,
            value,
            year=moment.year,
            month=moment.month,
            day=moment.day,
            fields=fields,
        )
        for value in range(last - count + 1, last + 1)
    ]
