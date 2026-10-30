"""Document naming: series parsing and atomic counter allocation.

``ARCHITECTURE.md`` §6.5: every document carries a human-readable ``name``
allocated from the entity's naming series (``meta.entity.naming_rule``,
e.g. ``{"series": "COMP-.#####"}``). A series mixes literal text with two
placeholders: runs of ``#`` (each run becomes the counter value, zero-padded
to the run length) and ``YYYY`` (the current UTC year). So ``COMP-.#####``
with counter 7 is ``COMP-00007``, and ``SO-.YYYY.-.#####`` in 2026 is
``SO-2026-00007``.

Allocation is one atomic upsert on ``core.naming_counter`` inside the
request transaction, so concurrent creates never reuse a name. The table is
RLS tenant-scoped; the counter key defaults to the series text itself, which
keeps per-series sequences apart within a tenant.

Series follow the Frappe convention: ``.`` separates parts, a part of only
``#`` is the counter (zero-padded to the part length), ``YYYY`` is the
current UTC year, and every other part is literal text.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Protocol
from uuid import UUID

from erp_core import errors

__all__ = ["allocate_name", "allocate_series_value", "render_series"]

_YEAR_TOKEN = "YYYY"


class CounterConnection(Protocol):
    """The slice of the request transaction naming needs (asyncpg compatible)."""

    async def fetchrow(self, query: str, *args: Any, **kwargs: Any) -> Any:
        """Run a query and return its single row."""
        ...


def render_series(series: str, value: int, *, year: int) -> str:
    """Render ``series`` with ``value`` and ``year`` filled in.

    Raises :class:`errors.ValidationError` when the series has no ``#``
    placeholder or the value is negative.
    """
    if "#" not in series:
        raise errors.ValidationError(f"Naming series {series!r} has no '#' placeholder")
    if value < 0:
        raise errors.ValidationError(f"Naming series {series!r} got negative value {value}")

    parts: list[str] = []
    for part in series.split("."):
        if part and set(part) == {"#"}:
            parts.append(str(value).zfill(len(part)))
        elif part == _YEAR_TOKEN:
            parts.append(f"{year:04d}")
        else:
            parts.append(part)
    return "".join(parts)


async def allocate_series_value(
    connection: CounterConnection,
    *,
    tenant_id: UUID,
    series_key: str,
) -> int:
    """Atomically take the next counter value for one tenant and series.

    ``connection`` is the request transaction's connection (RLS applies);
    the upsert both creates the counter row and bumps it, returning the new
    ``last_value``. Must run inside the document's transaction so a rolled
    back create also rolls back its allocation.
    """
    fetchrow = connection.fetchrow
    row = await fetchrow(
        "INSERT INTO core.naming_counter AS counter (tenant_id, series_key, last_value)"
        " VALUES ($1, $2, 1)"
        " ON CONFLICT (tenant_id, series_key)"
        " DO UPDATE SET last_value = counter.last_value + 1"
        " RETURNING last_value",
        tenant_id,
        series_key,
    )
    return int(row["last_value"])


async def allocate_name(
    connection: CounterConnection,
    *,
    tenant_id: UUID,
    series: str,
    series_key: str | None = None,
    year: int | None = None,
) -> str:
    """Allocate and render the next document name for ``series`` (§6.5)."""
    value = await allocate_series_value(
        connection, tenant_id=tenant_id, series_key=series_key or series
    )
    resolved_year = year if year is not None else datetime.now(UTC).year
    return render_series(series, value, year=resolved_year)
