"""Storing fetched rates without ever touching a person's rate.

Rates live in ``masterdata.CurrencyRate``, one per pair and day, stored as
"currency into base currency". For every rate this module wrote there is a
``FetchedRate`` row with the version of that write. A stored rate with
another version, or without such a row, belongs to a person and stays.

A rate a person enters the other way round needs nothing here: masterdata's
lookup compares both directions and prefers a person's rate of the same day.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from erp_core.naming import allocate_names
from erp_core.sdk import In, update_where, upsert_many

from erp_exchange_rates.conversion import Conversion
from erp_exchange_rates.plausibility import HeldBack, RateKey, hold_back
from erp_exchange_rates.tables import FETCHED_RATE

__all__ = ["MANUAL_SOURCE", "Counts", "Origin", "Stored", "newest_stored_day", "store_rates"]

#: ``source`` of a rate a person entered without naming one.
MANUAL_SOURCE: Final = "Manual"

_ORIGIN_SERIES: Final = "FXO-.YYYY.-.#####"
_PAIR_AND_DAY: Final = ("from_currency", "to_currency", "rate_date")
_ORIGIN_VALUES: Final = (
    "rate",
    "provider",
    "rate_type",
    "method",
    "published",
    "fetched_at",
    "replaced_by_person",
    "currency_rate",
    "written_version",
    "rate_fetch",
)
#: How far back the last rate of a currency is looked for to compare with.
_COMPARE_WITHIN: Final = timedelta(days=400)


@dataclass(frozen=True, slots=True)
class Origin:
    """Who published the rates, for the source label and the origins."""

    provider: str
    rate_type: str
    fetch_id: UUID

    @property
    def label(self) -> str:
        """The ``source`` users see on the currency rate."""
        return f"{self.provider} ({self.rate_type})"


@dataclass(slots=True)
class Counts:
    """What one run did to the stored rates."""

    added: int = 0
    corrected: int = 0
    unchanged: int = 0
    kept: int = 0


@dataclass(frozen=True, slots=True)
class Stored:
    """The result of :func:`store_rates`."""

    counts: Counts = field(default_factory=Counts)
    held_back: Sequence[HeldBack] = ()


@dataclass(frozen=True, slots=True)
class _Written:
    """A rate this module wrote (a ``FetchedRate`` row)."""

    id: UUID
    rate_id: UUID
    version: int
    replaced: bool

    def is_still(self, rate: Any) -> bool:
        """Whether nobody changed the stored rate since."""
        return bool((self.rate_id, self.version) == (rate.id, rate.version))


async def newest_stored_day(connection: Any, *, tenant_id: UUID, base: UUID) -> date | None:
    """The day of the newest rate this module ever wrote into ``base``."""
    newest: date | None = await connection.fetchval(
        "SELECT max(rate_date) FROM exchange_rates.fetched_rate"
        " WHERE tenant_id = $1 AND to_currency = $2 AND deleted_at IS NULL",
        tenant_id,
        base,
    )
    return newest


async def store_rates(
    connection: Any,
    service: Any,
    wanted: Mapping[RateKey, Conversion],
    origin: Origin,
    *,
    tenant_id: UUID,
    base: UUID,
    accept_changes: bool = False,
) -> Stored:
    """Bring the stored rates into ``base`` in line with ``wanted``.

    Everything is read and written in a handful of statements, however many
    rates there are. Run it in a transaction that holds the settings rows (see
    :func:`~erp_exchange_rates.companies.company_rates`).
    """
    if not wanted:
        return Stored()
    since, until = min(day for _, day in wanted), max(day for _, day in wanted)
    stored = {
        (rate.from_currency, rate.rate_date): rate
        for rate in await service.stored_rates(
            connection, tenant_id=tenant_id, to_currency=base, since=since, until=until
        )
    }
    written = await _written(connection, tenant_id, base, since, until)
    own = {
        key: rate for key, rate in stored.items() if key in written and written[key].is_still(rate)
    }
    held: list[HeldBack] = []
    if not accept_changes:
        theirs = {key: wanted[key] for key in wanted if key in stored and key not in own}
        entered = await service.persons_rates(
            connection,
            tenant_id=tenant_id,
            to_currency=base,
            since=since - _COMPARE_WITHIN,
            until=until,
        )
        last = await _last_before(connection, tenant_id, base, since)
        fetched_before = last.keys() | {currency for currency, _ in own}
        for rate in entered:
            # A first automatic rate has only a person's to be compared with.
            if rate.currency not in fetched_before:
                last[rate.currency] = rate.rate
        accepted, held = hold_back(
            {key: wanted[key] for key in wanted if key not in theirs},
            {key: rate.rate for key, rate in own.items()},
            last,
        )
        # Where a person decided on the rate of the day, there is nothing to ask.
        decided = {(rate.currency, rate.rate_date) for rate in entered}
        held = [item for item in held if (item.currency, item.day) not in decided]
        wanted = accepted | theirs

    counts = Counts()
    replaced: list[UUID] = []
    changes = []
    for key, conversion in wanted.items():
        current = stored.get(key)
        if current is not None and key not in own:
            counts.kept += 1
            if key in written and not written[key].replaced:
                replaced.append(written[key].id)
        elif current is not None and (current.rate, current.source) == (
            conversion.rate,
            origin.label,
        ):
            counts.unchanged += 1
        else:
            changes.append(
                service.new_rate(
                    from_currency=key[0],
                    to_currency=base,
                    rate_date=key[1],
                    rate=conversion.rate,
                    source=origin.label,
                    replaces=current,
                )
            )
    saved = await service.save_rates(connection, tenant_id=tenant_id, rates=changes)
    counts.corrected = sum((rate.from_currency, rate.rate_date) in own for rate in saved)
    counts.added = len(saved) - counts.corrected
    # A person got there first: theirs stays.
    counts.kept += len(changes) - len(saved)
    await _record_origins(connection, tenant_id, saved, wanted, origin)
    if replaced:
        await update_where(
            connection,
            FETCHED_RATE,
            {"replaced_by_person": True},
            {"id": In(replaced)},
            tenant_id=tenant_id,
        )
    return Stored(counts, held)


async def _written(
    connection: Any, tenant_id: UUID, base: UUID, since: date, until: date
) -> dict[RateKey, _Written]:
    rows = await connection.fetch(
        "SELECT id, from_currency, rate_date, currency_rate, written_version, replaced_by_person"
        " FROM exchange_rates.fetched_rate"
        " WHERE tenant_id = $1 AND to_currency = $2"
        " AND rate_date BETWEEN $3 AND $4 AND deleted_at IS NULL",
        tenant_id,
        base,
        since,
        until,
    )
    return {
        (row["from_currency"], row["rate_date"]): _Written(
            id=row["id"],
            rate_id=row["currency_rate"],
            version=int(row["written_version"]),
            replaced=bool(row["replaced_by_person"]),
        )
        for row in rows
    }


async def _last_before(
    connection: Any, tenant_id: UUID, base: UUID, day: date
) -> dict[UUID, Decimal]:
    """The last automatic rate of every currency before ``day``."""
    rows = await connection.fetch(
        "SELECT DISTINCT ON (from_currency) from_currency, rate FROM exchange_rates.fetched_rate"
        " WHERE tenant_id = $1 AND to_currency = $2 AND rate_date < $3 AND rate_date >= $4"
        " AND deleted_at IS NULL ORDER BY from_currency, rate_date DESC",
        tenant_id,
        base,
        day,
        day - _COMPARE_WITHIN,
    )
    return {row["from_currency"]: Decimal(row["rate"]) for row in rows}


async def _record_origins(
    connection: Any,
    tenant_id: UUID,
    saved: Sequence[Any],
    wanted: Mapping[RateKey, Conversion],
    origin: Origin,
) -> None:
    now = datetime.now(UTC)
    names = await allocate_names(
        connection, count=len(saved), tenant_id=tenant_id, series=_ORIGIN_SERIES
    )
    rows = []
    for rate, name in zip(saved, names, strict=True):
        conversion = wanted[rate.from_currency, rate.rate_date]
        rows.append(
            {
                "name": name,
                "from_currency": rate.from_currency,
                "to_currency": rate.to_currency,
                "rate_date": rate.rate_date,
                "rate": rate.rate,
                "provider": origin.provider,
                "rate_type": origin.rate_type,
                "method": conversion.method,
                "published": conversion.published,
                "fetched_at": now,
                "replaced_by_person": False,
                "currency_rate": rate.id,
                "written_version": rate.version,
                "rate_fetch": origin.fetch_id,
            }
        )
    await upsert_many(
        connection,
        FETCHED_RATE,
        rows,
        conflict=_PAIR_AND_DAY,
        conflict_where={"deleted_at": None},
        update=_ORIGIN_VALUES,
        tenant_id=tenant_id,
    )
