"""Stored exchange rates for modules that keep them up to date.

``masterdata.CurrencyRate`` belongs to this module, so a module that brings
rates in (a bank feed, an import) reads and writes them here, never in SQL
of its own. Every write names the row it replaces: when somebody changed or
created the rate meanwhile, nothing is written and the caller is told, so an
automatic rate can never overwrite a person's.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Final
from uuid import UUID

from erp_core.naming import allocate_name
from erp_core.sdk import NOW, Table, update, upsert

if TYPE_CHECKING:
    import asyncpg

__all__ = ["StoredRate", "currency_ids", "remove_rate", "save_rate", "stored_rates"]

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
    connection: asyncpg.Connection, *, tenant_id: UUID, currency: UUID, since: date, until: date
) -> list[StoredRate]:
    """Live rates into or out of ``currency`` dated ``since`` to ``until``."""
    rows = await connection.fetch(
        "select id, from_currency, to_currency, rate_date, rate, source, version"
        " from masterdata.currency_rate"
        " where tenant_id = $1 and (from_currency = $2 or to_currency = $2)"
        " and rate_date between $3 and $4 and deleted_at is null",
        tenant_id,
        currency,
        since,
        until,
    )
    return [_stored(row) for row in rows]


async def save_rate(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    from_currency: UUID,
    to_currency: UUID,
    on_date: date,
    rate: Decimal,
    source: str,
    replaces: StoredRate | None = None,
) -> StoredRate | None:
    """Store one rate; ``None`` when somebody else got there first.

    Without ``replaces`` the pair must have no rate for ``on_date``; with it,
    that row must still be the version the caller read.
    """
    if replaces is None:
        name = await allocate_name(connection, tenant_id=tenant_id, series=RATE_SERIES)
        created = await upsert(
            connection,
            CURRENCY_RATE,
            {
                "name": name,
                "from_currency": from_currency,
                "to_currency": to_currency,
                "rate_date": on_date,
                "rate": rate,
                "source": source,
            },
            conflict=["from_currency", "to_currency", "rate_date"],
            conflict_where={"deleted_at": None},
            tenant_id=tenant_id,
        )
        return _stored(created) if created is not None else None
    changed = await update(
        connection,
        CURRENCY_RATE,
        replaces.id,
        {
            "rate": rate,
            "source": source,
            "modified_by": None,
        },
        where={"version": replaces.version, "deleted_at": None},
        tenant_id=tenant_id,
    )
    return _stored(changed) if changed is not None else None


async def remove_rate(
    connection: asyncpg.Connection, *, tenant_id: UUID, stored: StoredRate
) -> bool:
    """Soft-delete one rate; ``False`` when it changed since it was read."""
    removed = await update(
        connection,
        CURRENCY_RATE,
        stored.id,
        {
            "deleted_at": NOW,
            "modified_by": None,
        },
        where={"version": stored.version, "deleted_at": None},
        tenant_id=tenant_id,
    )
    return removed is not None
