"""Currency services: rounding rules and exchange-rate conversion.

Money is always :class:`~decimal.Decimal` — never float. Rounding follows
the currency's own ``decimal_places`` and ``rounding`` rule (half-up by
default); conversion looks up the append-only ``masterdata.CurrencyRate``
history with a clear error when no quote exists (``ARCHITECTURE.md`` §20,
issue #45).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_DOWN, ROUND_HALF_EVEN, ROUND_HALF_UP, ROUND_UP, Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any, Final
from uuid import UUID

from erp_masterdata.errors import MasterdataError, MissingRateError, UnknownCurrencyError
from erp_masterdata.rates import (
    NewRate,
    PersonsRate,
    StoredRate,
    currency_ids,
    persons_rates,
    save_rates,
    stored_rates,
)

if TYPE_CHECKING:
    import asyncpg

__all__ = [
    "CURRENCY_SERVICE",
    "CurrencyRule",
    "CurrencyService",
    "active_currencies",
    "convert_currency",
    "get_rate",
    "quote_by_code",
    "round_currency",
]

#: Service name other modules ask the registry for (``ARCHITECTURE.md`` §10.7).
CURRENCY_SERVICE: Final = "masterdata.currency"

#: Rounding rule names stored on ``masterdata.Currency.rounding``.
ROUNDINGS: Final = {
    "half_up": ROUND_HALF_UP,
    "half_even": ROUND_HALF_EVEN,
    "up": ROUND_UP,
    "down": ROUND_DOWN,
}


def _coerce_amount(amount: Decimal | str | int) -> Decimal:
    """Coerce ``amount`` to :class:`Decimal` without touching float."""
    if isinstance(amount, Decimal):
        return amount
    if isinstance(amount, int):
        return Decimal(amount)
    if isinstance(amount, str):
        try:
            return Decimal(amount)
        except InvalidOperation as exc:
            raise MasterdataError(f"Invalid amount {amount!r}: not a decimal number.") from exc
    raise MasterdataError(f"Invalid amount {amount!r}: expected Decimal, str or int, never float.")


def round_currency(
    amount: Decimal | str | int, *, decimal_places: int, rounding: str = "half_up"
) -> Decimal:
    """Round ``amount`` to ``decimal_places`` with the ``rounding`` rule.

    ``rounding`` is one of ``half_up`` (default), ``half_even``, ``up``
    (away from zero) or ``down`` (toward zero) — the values stored on
    ``masterdata.Currency.rounding``. Amounts never pass through float:
    a float argument is rejected instead of silently rounded.
    """
    if isinstance(amount, float):
        raise MasterdataError(
            f"Invalid amount {amount!r}: float arithmetic loses money, pass Decimal instead."
        )
    if not isinstance(decimal_places, int) or isinstance(decimal_places, bool):
        raise MasterdataError(
            f"Invalid decimal_places {decimal_places!r}: expected an int between 0 and 6."
        )
    if not 0 <= decimal_places <= 6:
        raise MasterdataError(
            f"Invalid decimal_places {decimal_places!r}: expected an int between 0 and 6."
        )
    try:
        mode = ROUNDINGS[rounding]
    except KeyError as exc:
        raise MasterdataError(
            f"Invalid rounding {rounding!r}: expected one of {sorted(ROUNDINGS)}."
        ) from exc
    quantum = Decimal(1).scaleb(-decimal_places)
    return _coerce_amount(amount).quantize(quantum, rounding=mode)


async def _currency_or_raise(
    connection: asyncpg.Connection, *, tenant_id: UUID, currency_id: UUID
) -> Mapping[str, Any]:
    """Load one active currency row or raise :class:`UnknownCurrencyError`."""
    row = await connection.fetchrow(
        "select id, code, decimal_places, rounding from masterdata.currency"
        " where tenant_id = $1 and id = $2 and deleted_at is null",
        tenant_id,
        currency_id,
    )
    if row is None:
        raise UnknownCurrencyError(f"Unknown currency {currency_id} for this tenant.")
    return {key: row[key] for key in row.keys()}  # noqa: SIM118


#: How long an automatic rate in the direction asked for stays in use against a
#: newer automatic one stored the other way round (see :func:`_in_use`).
OWN_DIRECTION_DAYS: Final = 7


async def _rate_in_use(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    from_currency: UUID,
    to_currency: UUID,
    on_date: date,
) -> Decimal | None:
    """The rate documents dated ``on_date`` use, or ``None`` without any.

    Reads the newest rate of the pair in each direction: two index lookups,
    whatever the length of the history.
    """
    rows = await connection.fetch(
        "(select r.rate, r.rate_date, r.modified_by is not null as by_person, true as direct"
        " from masterdata.currency_rate r"
        " where r.tenant_id = $1 and r.from_currency = $2 and r.to_currency = $3"
        " and r.rate_date <= $4 and r.deleted_at is null"
        " order by r.rate_date desc limit 1)"
        " union all"
        " (select r.rate, r.rate_date, r.modified_by is not null as by_person, false as direct"
        " from masterdata.currency_rate r"
        " where r.tenant_id = $1 and r.from_currency = $3 and r.to_currency = $2"
        " and r.rate_date <= $4 and r.deleted_at is null"
        " order by r.rate_date desc limit 1)",
        tenant_id,
        from_currency,
        to_currency,
        on_date,
    )
    return _in_use(rows)


def _in_use(rows: Sequence[Mapping[str, Any]]) -> Decimal | None:
    """The rate a document uses, out of the newest one in each direction.

    The newer rate counts, whichever way round it is stored. On the same day a
    person's rate goes before an automatic one (a write without a user), and
    then the stored direction before the inverse.

    One exception, between two *automatic* rates: a newer one stored the other
    way round does not replace one in the direction asked for that is at most
    :data:`OWN_DIRECTION_DAYS` old. Banks close on different days, and a tenant
    may keep forint rates from one bank and euro rates from another: on a
    Hungarian holiday, euros into forints stay at the last forint rate instead
    of borrowing the other bank's. A person's rate has no such privilege: it
    counts until a newer rate arrives, from anybody and in either direction.
    """
    direct = next((row for row in rows if row["direct"]), None)
    opposite = next((row for row in rows if not row["direct"]), None)
    if direct is None or opposite is None:
        chosen = direct if direct is not None else opposite
    elif opposite["rate_date"] == direct["rate_date"]:
        chosen = opposite if opposite["by_person"] and not direct["by_person"] else direct
    elif opposite["rate_date"] < direct["rate_date"]:
        chosen = direct
    else:
        days = (opposite["rate_date"] - direct["rate_date"]).days
        both_automatic = not (opposite["by_person"] or direct["by_person"])
        chosen = direct if both_automatic and days <= OWN_DIRECTION_DAYS else opposite
    if chosen is None:
        return None
    rate = Decimal(chosen["rate"])
    if rate <= 0:
        return None
    return rate if chosen["direct"] else Decimal(1) / rate


async def get_rate(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    from_currency: UUID,
    to_currency: UUID,
    on_date: date,
) -> Decimal:
    """The ``from_currency`` → ``to_currency`` rate in use on ``on_date``.

    Quotes say how many ``to_currency`` units one ``from_currency`` unit
    buys. The newest quote on or before the date counts, in either direction
    (``1 / rate`` for the inverse pair; :func:`_in_use` has the details), and
    ``1`` for a currency against itself. Raises :class:`MissingRateError` when
    the history holds neither direction. Rates keep full stored precision —
    rounding applies to money amounts in :func:`convert_currency`, never to
    the quote itself.
    """
    if from_currency == to_currency:
        return Decimal(1)
    rate = await _rate_in_use(
        connection,
        tenant_id=tenant_id,
        from_currency=from_currency,
        to_currency=to_currency,
        on_date=on_date,
    )
    if rate is None:
        raise MissingRateError(
            f"No rate for this currency pair on or before {on_date.isoformat()}."
        )
    return rate


async def convert_currency(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    amount: Decimal | str | int,
    from_currency: UUID,
    to_currency: UUID,
    on_date: date,
) -> Decimal:
    """Convert ``amount`` between currencies at the ``on_date`` quote.

    The result rounds with the *target* currency's own decimal places and
    rounding rule, so ledgers in JPY stay whole yen while ledgers in BHD
    keep three decimals.
    """
    rate = await get_rate(
        connection,
        tenant_id=tenant_id,
        from_currency=from_currency,
        to_currency=to_currency,
        on_date=on_date,
    )
    target = await _currency_or_raise(connection, tenant_id=tenant_id, currency_id=to_currency)
    await _currency_or_raise(connection, tenant_id=tenant_id, currency_id=from_currency)
    return round_currency(
        _coerce_amount(amount) * rate,
        decimal_places=int(target["decimal_places"]),
        rounding=str(target["rounding"]),
    )


@dataclass(frozen=True, slots=True)
class CurrencyRule:
    """One active currency's rounding rule, keyed by its upper-case ISO code."""

    code: str
    decimal_places: int
    rounding: str


async def active_currencies(
    connection: asyncpg.Connection, *, tenant_id: UUID, codes: Iterable[str]
) -> dict[str, CurrencyRule]:
    """Rounding rules of the active currencies among ``codes``, in one query.

    Keys are upper-case codes; unknown, inactive or deleted codes are
    absent, so the caller decides whether that refuses the document. An
    unknown rounding name reads as ``half_up``.
    """
    wanted = sorted({str(code).strip().upper() for code in codes if code})
    if not wanted:
        return {}
    rows = await connection.fetch(
        "select upper(code) as code, decimal_places, rounding from masterdata.currency"
        " where tenant_id = $1 and upper(code) = any($2::text[])"
        " and active and deleted_at is null",
        tenant_id,
        wanted,
    )
    rules: dict[str, CurrencyRule] = {}
    for row in rows:
        rounding = str(row["rounding"] or "half_up")
        rules[str(row["code"])] = CurrencyRule(
            code=str(row["code"]),
            decimal_places=int(row["decimal_places"]),
            rounding=rounding if rounding in ROUNDINGS else "half_up",
        )
    return rules


async def quote_by_code(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    from_code: str,
    to_code: str,
    on_date: date,
) -> Decimal | None:
    """The rate in use on ``on_date`` between two currency codes.

    Both currencies must be active. The rules are those of :func:`get_rate`.
    Returns ``None`` when neither direction has a positive quote; the
    rate keeps its stored precision (callers quantize to their scale).
    """
    if from_code.upper() == to_code.upper():
        return Decimal(1)
    rows = await connection.fetch(
        "select id, upper(code) as code from masterdata.currency"
        " where tenant_id = $1 and upper(code) = any($2::text[])"
        " and active and deleted_at is null",
        tenant_id,
        [from_code.upper(), to_code.upper()],
    )
    ids = {str(row["code"]): UUID(str(row["id"])) for row in rows}
    if len(ids) < 2:
        return None
    return await _rate_in_use(
        connection,
        tenant_id=tenant_id,
        from_currency=ids[from_code.upper()],
        to_currency=ids[to_code.upper()],
        on_date=on_date,
    )


class CurrencyService:
    """Registry service behind ``masterdata.currency`` (``ARCHITECTURE.md`` §10.7).

    Thin async facade over this module's functions so other modules call
    one named service instead of querying ``masterdata`` tables. It is an
    internal service: it returns rounding rules and quotes for posting and
    totals, never records to a user, so no record rules apply. All money
    stays :class:`~decimal.Decimal`.
    """

    async def rate(
        self,
        connection: asyncpg.Connection,
        *,
        tenant_id: UUID,
        from_currency: UUID,
        to_currency: UUID,
        on_date: date,
    ) -> Decimal:
        """Latest pair quote on or before ``on_date`` (see :func:`get_rate`)."""
        return await get_rate(
            connection,
            tenant_id=tenant_id,
            from_currency=from_currency,
            to_currency=to_currency,
            on_date=on_date,
        )

    async def convert(
        self,
        connection: asyncpg.Connection,
        *,
        tenant_id: UUID,
        amount: Decimal | str | int,
        from_currency: UUID,
        to_currency: UUID,
        on_date: date,
    ) -> Decimal:
        """Convert ``amount`` at the ``on_date`` quote (see :func:`convert_currency`)."""
        return await convert_currency(
            connection,
            tenant_id=tenant_id,
            amount=amount,
            from_currency=from_currency,
            to_currency=to_currency,
            on_date=on_date,
        )

    async def active_currencies(
        self, connection: asyncpg.Connection, *, tenant_id: UUID, codes: Iterable[str]
    ) -> dict[str, CurrencyRule]:
        """Rounding rules of the active ``codes`` (see :func:`active_currencies`)."""
        return await active_currencies(connection, tenant_id=tenant_id, codes=codes)

    async def quote(
        self,
        connection: asyncpg.Connection,
        *,
        tenant_id: UUID,
        from_code: str,
        to_code: str,
        on_date: date,
    ) -> Decimal | None:
        """Latest quote between two currency codes (see :func:`quote_by_code`)."""
        return await quote_by_code(
            connection, tenant_id=tenant_id, from_code=from_code, to_code=to_code, on_date=on_date
        )

    async def currency_ids(
        self, connection: asyncpg.Connection, *, tenant_id: UUID
    ) -> dict[str, UUID]:
        """Active currencies by code (see :func:`~erp_masterdata.rates.currency_ids`)."""
        return await currency_ids(connection, tenant_id=tenant_id)

    async def stored_rates(
        self,
        connection: asyncpg.Connection,
        *,
        tenant_id: UUID,
        to_currency: UUID,
        since: date,
        until: date,
    ) -> list[StoredRate]:
        """Rates into one currency (see :func:`~erp_masterdata.rates.stored_rates`)."""
        return await stored_rates(
            connection, tenant_id=tenant_id, to_currency=to_currency, since=since, until=until
        )

    async def persons_rates(
        self,
        connection: asyncpg.Connection,
        *,
        tenant_id: UUID,
        to_currency: UUID,
        since: date,
        until: date,
    ) -> list[PersonsRate]:
        """People's own rates (see :func:`~erp_masterdata.rates.persons_rates`)."""
        return await persons_rates(
            connection, tenant_id=tenant_id, to_currency=to_currency, since=since, until=until
        )

    def new_rate(
        self,
        *,
        from_currency: UUID,
        to_currency: UUID,
        rate_date: date,
        rate: Decimal,
        source: str,
        replaces: StoredRate | None = None,
    ) -> NewRate:
        """One entry for :meth:`save_rates`."""
        return NewRate(from_currency, to_currency, rate_date, rate, source, replaces)

    async def save_rates(
        self, connection: asyncpg.Connection, *, tenant_id: UUID, rates: Sequence[NewRate]
    ) -> list[StoredRate]:
        """Create or replace rates (see :func:`~erp_masterdata.rates.save_rates`)."""
        return await save_rates(connection, tenant_id=tenant_id, rates=rates)

    def round(
        self,
        amount: Decimal | str | int,
        *,
        decimal_places: int,
        rounding: str = "half_up",
    ) -> Decimal:
        """Round ``amount`` with a currency's rule (see :func:`round_currency`)."""
        return round_currency(amount, decimal_places=decimal_places, rounding=rounding)
