"""Writing fetched rates without ever touching a person's rate.

Rates live in ``masterdata.CurrencyRate``, one per pair and day, stored as
"currency into base currency". For every rate this module wrote there is a
``FetchedRate`` row with the version of that write. A stored rate with
another version, or without such a row, belongs to a person and stays.

A person may also enter a rate the other way round (base currency into
currency). The lookup prefers the stored direction, so for that day this
module stores the person's rate turned around instead of the bank's.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from erp_core.naming import allocate_name
from erp_core.sdk import delete, insert, update

from erp_exchange_rates.conversion import OWN_INVERTED, Conversion, invert
from erp_exchange_rates.tables import FETCHED_RATE

__all__ = ["MANUAL_SOURCE", "Counts", "Origin", "RateKey", "Reconciler"]

#: ``source`` of a rate a person entered without naming one.
MANUAL_SOURCE: Final = "Manual"

_ORIGIN_SERIES: Final = "FXO-.YYYY.-.#####"

#: A currency and a day; the other side is always the base currency.
type RateKey = tuple[UUID, date]


@dataclass(frozen=True, slots=True)
class Origin:
    """Who published the wanted rates, for the source label and the origins."""

    provider: str
    rate_type: str
    fetch_id: UUID | None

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
class _Written:
    """A rate this module wrote (a ``FetchedRate`` row)."""

    id: UUID
    rate_id: UUID
    version: int
    method: str
    replaced: bool


type _Direction = tuple[UUID, UUID, date]


@dataclass(frozen=True, slots=True)
class _Target:
    """The value one pair and day should have."""

    rate: Decimal
    source: str
    method: str
    published: str
    origin: Origin | None


class Reconciler:
    """Brings the stored rates into one base currency up to date.

    Run it inside a transaction that holds the tenant's settings rows (see
    :func:`~erp_exchange_rates.companies.company_rates`).
    """

    def __init__(
        self,
        connection: Any,
        service: Any,
        *,
        tenant_id: UUID,
        base: tuple[str, UUID],
        codes: Mapping[UUID, str],
    ) -> None:
        self._connection = connection
        self._service = service
        self._tenant_id = tenant_id
        self._base_code, self._base = base
        self._codes = codes
        self._stored: dict[_Direction, Any] = {}
        self._written: dict[_Direction, _Written] = {}

    async def apply(
        self, wanted: Mapping[RateKey, Conversion], origin: Origin, *, since: date, until: date
    ) -> Counts:
        """Store ``wanted`` for the period, except where a person's rate decides."""
        await self._load(since, until)
        keys = set(wanted)
        for source, target, day in self._stored:
            if source == self._base and self._is_persons((source, target, day)):
                keys.add((target, day))
        for (source, target, day), written in self._written.items():
            if target == self._base and written.method == OWN_INVERTED:
                keys.add((source, day))
        return await self._reconcile(keys, wanted, origin)

    async def follow_person(self, key: RateKey) -> None:
        """React to a rate a person just saved for ``key``, in either direction."""
        await self._load(key[1], key[1])
        await self._reconcile({key}, {}, None)

    async def _load(self, since: date, until: date) -> None:
        rates = await self._service.stored_rates(
            self._connection,
            tenant_id=self._tenant_id,
            currency=self._base,
            since=since,
            until=until,
        )
        self._stored = {
            (rate.from_currency, rate.to_currency, rate.rate_date): rate for rate in rates
        }
        rows = await self._connection.fetch(
            "SELECT id, from_currency, to_currency, rate_date, currency_rate, written_version,"
            " method, replaced_by_person FROM exchange_rates.fetched_rate"
            " WHERE tenant_id = $1 AND (from_currency = $2 OR to_currency = $2)"
            " AND rate_date BETWEEN $3 AND $4 AND deleted_at IS NULL",
            self._tenant_id,
            self._base,
            since,
            until,
        )
        self._written = {
            (row["from_currency"], row["to_currency"], row["rate_date"]): _Written(
                id=row["id"],
                rate_id=row["currency_rate"],
                version=int(row["written_version"]),
                method=str(row["method"]),
                replaced=bool(row["replaced_by_person"]),
            )
            for row in rows
        }

    def _is_persons(self, direction: _Direction) -> bool:
        """Whether a stored rate is anything but this module's own last write."""
        stored = self._stored.get(direction)
        if stored is None:
            return False
        written = self._written.get(direction)
        return written is None or (written.rate_id, written.version) != (stored.id, stored.version)

    async def _reconcile(
        self,
        keys: Collection[RateKey],
        wanted: Mapping[RateKey, Conversion],
        origin: Origin | None,
    ) -> Counts:
        counts = Counts()
        for currency, day in sorted(keys, key=lambda key: (key[1], str(key[0]))):
            direction = (currency, self._base, day)
            if self._is_persons(direction):
                counts.kept += 1
                await self._mark_replaced(direction)
                continue
            target = self._target(currency, day, wanted.get((currency, day)), origin)
            if target is None:
                await self._drop_orphan(direction)
            else:
                await self._store(direction, target, counts)
        return counts

    def _target(
        self, currency: UUID, day: date, conversion: Conversion | None, origin: Origin | None
    ) -> _Target | None:
        """A person's opposite rate first, then the bank's."""
        opposite = (self._base, currency, day)
        if self._is_persons(opposite):
            stored = self._stored[opposite]
            code = self._codes.get(currency, "?")
            return _Target(
                rate=invert(stored.rate),
                source=stored.source or MANUAL_SOURCE,
                method=OWN_INVERTED,
                published=f"1 {self._base_code} = {stored.rate} {code}",
                origin=None,
            )
        if conversion is None or origin is None:
            return None
        return _Target(
            rate=conversion.rate,
            source=origin.label,
            method=conversion.method,
            published=conversion.published,
            origin=origin,
        )

    async def _store(self, direction: _Direction, target: _Target, counts: Counts) -> None:
        stored = self._stored.get(direction)
        if stored is not None and (stored.rate, stored.source) == (target.rate, target.source):
            counts.unchanged += 1
            return
        from_currency, to_currency, day = direction
        saved = await self._service.save_rate(
            self._connection,
            tenant_id=self._tenant_id,
            from_currency=from_currency,
            to_currency=to_currency,
            on_date=day,
            rate=target.rate,
            source=target.source,
            replaces=stored,
        )
        if saved is None:
            # A person saved this rate since it was read: theirs stays.
            counts.kept += 1
            return
        await self._record(direction, target, saved)
        if target.method == OWN_INVERTED:
            counts.kept += 1
        elif stored is None:
            counts.added += 1
        else:
            counts.corrected += 1

    async def _record(self, direction: _Direction, target: _Target, saved: Any) -> None:
        from_currency, to_currency, day = direction
        values = {
            "rate": target.rate,
            "provider": target.origin.provider if target.origin else None,
            "rate_type": target.origin.rate_type if target.origin else None,
            "method": target.method,
            "published": target.published,
            "fetched_at": datetime.now(UTC),
            "replaced_by_person": False,
            "currency_rate": saved.id,
            "written_version": saved.version,
            "rate_fetch": target.origin.fetch_id if target.origin else None,
        }
        written = self._written.get(direction)
        if written is not None:
            await update(
                self._connection, FETCHED_RATE, written.id, values, tenant_id=self._tenant_id
            )
            return
        name = await allocate_name(
            self._connection, tenant_id=self._tenant_id, series=_ORIGIN_SERIES
        )
        await insert(
            self._connection,
            FETCHED_RATE,
            {
                "name": name,
                "from_currency": from_currency,
                "to_currency": to_currency,
                "rate_date": day,
                **values,
            },
            tenant_id=self._tenant_id,
        )

    async def _mark_replaced(self, direction: _Direction) -> None:
        written = self._written.get(direction)
        if written is not None and not written.replaced:
            await update(
                self._connection,
                FETCHED_RATE,
                written.id,
                {"replaced_by_person": True},
                tenant_id=self._tenant_id,
            )

    async def _drop_orphan(self, direction: _Direction) -> None:
        """Remove a turned-around rate whose original the person took away."""
        stored, written = self._stored.get(direction), self._written.get(direction)
        if stored is None or written is None or written.method != OWN_INVERTED:
            return
        if await self._service.remove_rate(
            self._connection, tenant_id=self._tenant_id, stored=stored
        ):
            await delete(self._connection, FETCHED_RATE, written.id, tenant_id=self._tenant_id)
