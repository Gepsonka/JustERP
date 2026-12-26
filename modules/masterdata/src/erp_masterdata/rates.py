"""Stored exchange rates for modules that keep them up to date.

``masterdata.CurrencyRate`` belongs to this module, so a module that brings
rates in (a bank feed, an import) reads and writes them here, never in SQL
of its own. Every write names the row it replaces: when somebody changed or
created the rate meanwhile, nothing is written and the caller is told, so an
automatic rate can never overwrite a person's.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Final
from uuid import UUID

from erp_core.naming import allocate_names
from erp_core.sdk import Table, upsert_many

if TYPE_CHECKING:
    import asyncpg

__all__ = [
    "NewRate",
    "PersonsRate",
    "StoredRate",
    "currency_ids",
    "persons_rates",
    "save_rates",
    "stored_rates",
]

CURRENCY_RATE: Final = Table(
    "masterdata.currency_rate",
    columns=(
        "name",
        "from_currency",
        "to_currency",
        "rate_date",
        "rate",
        "source",
        "modified_by",
        "modified_at",
        "version",
        "deleted_at",
    ),
)
_PAIR_AND_DAY: Final = ("from_currency", "to_currency", "rate_date")

#: Naming series of ``metadata/entities/currency_rate.yaml``.
RATE_SERIES: Final = "FX-.YYYY.-.#####"


@dataclass(frozen=True, slots=True)
class StoredRate:
    """One live rate: ``rate`` units of ``to_currency`` for one ``from_currency``."""

    id: UUID
    from_currency: UUID
    to_currency: UUID
    rate_date: date
    rate: Decimal
    source: str | None
    version: int


@dataclass(frozen=True, slots=True)
class PersonsRate:
    """A rate a person entered, as the worth of one ``currency`` in the other."""

    currency: UUID
    rate_date: date
    rate: Decimal


@dataclass(frozen=True, slots=True)
class NewRate:
    """A rate to store; ``replaces`` is the row it takes the place of, as read."""

    from_currency: UUID
    to_currency: UUID
    rate_date: date
    rate: Decimal
    source: str
    replaces: StoredRate | None = None


def _stored(row: Mapping[str, Any]) -> StoredRate:
    return StoredRate(
        id=UUID(str(row["id"])),
        from_currency=UUID(str(row["from_currency"])),
        to_currency=UUID(str(row["to_currency"])),
        rate_date=row["rate_date"],
        rate=Decimal(row["rate"]),
        source=row["source"],
        version=int(row["version"]),
    )


async def currency_ids(connection: asyncpg.Connection, *, tenant_id: UUID) -> dict[str, UUID]:
    """Every active currency of the tenant: upper-case ISO code to id."""
    rows = await connection.fetch(
        "select id, upper(code) as code from masterdata.currency"
        " where tenant_id = $1 and active and deleted_at is null",
        tenant_id,
    )
    return {str(row["code"]): UUID(str(row["id"])) for row in rows}


async def stored_rates(
    connection: asyncpg.Connection, *, tenant_id: UUID, to_currency: UUID, since: date, until: date
) -> list[StoredRate]:
    """Live rates into ``to_currency`` dated ``since`` to ``until``."""
    rows = await connection.fetch(
        "select id, from_currency, to_currency, rate_date, rate, source, version"
        " from masterdata.currency_rate"
        " where tenant_id = $1 and to_currency = $2"
        " and rate_date between $3 and $4 and deleted_at is null",
        tenant_id,
        to_currency,
        since,
        until,
    )
    return [_stored(row) for row in rows]


async def persons_rates(
    connection: asyncpg.Connection, *, tenant_id: UUID, to_currency: UUID, since: date, until: date
) -> list[PersonsRate]:
    """What people entered for ``to_currency``, whichever way round, oldest first."""
    rows = await connection.fetch(
        "select from_currency, to_currency, rate_date, rate from masterdata.currency_rate"
        " where tenant_id = $1 and (to_currency = $2 or from_currency = $2)"
        " and rate_date between $3 and $4 and modified_by is not null and deleted_at is null"
        " order by rate_date",
        tenant_id,
        to_currency,
        since,
        until,
    )
    return [
        PersonsRate(row["from_currency"], row["rate_date"], Decimal(row["rate"]))
        if row["to_currency"] == to_currency
        else PersonsRate(row["to_currency"], row["rate_date"], Decimal(1) / Decimal(row["rate"]))
        for row in rows
    ]


async def save_rates(
    connection: asyncpg.Connection, *, tenant_id: UUID, rates: Sequence[NewRate]
) -> list[StoredRate]:
    """Store many rates with a few statements; return those that were stored.

    A rate is left out when somebody else got there first: without
    ``replaces`` the pair must have no rate for that day, with it that row must
    still be the version the caller read, and nobody may be changing it right
    now. The rows are written without a user, which marks them as automatic for
    the lookup (:func:`erp_masterdata.money.get_rate`).
    """
    added = [rate for rate in rates if rate.replaces is None]
    names = await allocate_names(
        connection, count=len(added), tenant_id=tenant_id, series=RATE_SERIES
    )
    stored = await upsert_many(
        connection,
        CURRENCY_RATE,
        [_row(rate, name) for rate, name in zip(added, names, strict=True)],
        conflict=_PAIR_AND_DAY,
        conflict_where={"deleted_at": None},
        tenant_id=tenant_id,
    )
    replacing = {rate.replaces.id: rate for rate in rates if rate.replaces is not None}
    unchanged = await connection.fetch(
        "select id, name, version from masterdata.currency_rate"
        " where tenant_id = $1 and id = any($2::uuid[]) and deleted_at is null"
        " order by id for update skip locked",
        tenant_id,
        list(replacing),
    )
    # The rows exist and are locked, so every one of these is an update.
    stored += await upsert_many(
        connection,
        CURRENCY_RATE,
        [
            _row(replacing[row["id"]], row["name"])
            for row in unchanged
            if _version_read(replacing[row["id"]]) == row["version"]
        ],
        conflict=_PAIR_AND_DAY,
        conflict_where={"deleted_at": None},
        update=["rate", "source", "modified_by"],
        tenant_id=tenant_id,
    )
    return [_stored(row) for row in stored]


def _version_read(rate: NewRate) -> int | None:
    return rate.replaces.version if rate.replaces is not None else None


def _row(rate: NewRate, name: str) -> dict[str, Any]:
    return {
        "name": name,
        "from_currency": rate.from_currency,
        "to_currency": rate.to_currency,
        "rate_date": rate.rate_date,
        "rate": rate.rate,
        "source": rate.source,
        "modified_by": None,
    }
