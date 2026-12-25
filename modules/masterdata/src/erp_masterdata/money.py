"""Currency services: rounding rules and exchange-rate conversion.

Money is always :class:`~decimal.Decimal` — never float. Rounding follows
the currency's own ``decimal_places`` and ``rounding`` rule (half-up by
default); conversion looks up the append-only ``masterdata.CurrencyRate``
history with a clear error when no quote exists (``ARCHITECTURE.md`` §20,
issue #45).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_DOWN, ROUND_HALF_EVEN, ROUND_HALF_UP, ROUND_UP, Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any, Final
from uuid import UUID

from erp_masterdata.errors import MasterdataError, MissingRateError, UnknownCurrencyError
from erp_masterdata.rates import (
    StoredRate,
    currency_ids,
    remove_rate,
    save_rate,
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


async def get_rate(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    from_currency: UUID,
    to_currency: UUID,
    on_date: date,
) -> Decimal:
    """Latest ``from_currency`` → ``to_currency`` quote on or before ``on_date``.

    Quotes say how many ``to_currency`` units one ``from_currency`` unit
    buys. The lookup prefers the stored direction, then the inverse pair
    (``1 / rate``), then ``1`` for a currency against itself, and raises
    :class:`MissingRateError` when the history holds neither direction.
    Rates keep full stored precision — rounding applies to money amounts
    in :func:`convert_currency`, never to the quote itself.
    """
    if from_currency == to_currency:
        return Decimal(1)
    row = await connection.fetchrow(
        "select rate from masterdata.currency_rate"
        " where tenant_id = $1 and from_currency = $2 and to_currency = $3"
        " and rate_date <= $4 and deleted_at is null"
        " order by rate_date desc limit 1",
        tenant_id,
        from_currency,
        to_currency,
        on_date,
    )
    if row is not None:
        return Decimal(row["rate"])
    inverse = await connection.fetchrow(
        "select rate from masterdata.currency_rate"
        " where tenant_id = $1 and from_currency = $2 and to_currency = $3"
        " and rate_date <= $4 and deleted_at is null"
        " order by rate_date desc limit 1",
        tenant_id,
        to_currency,
        from_currency,
        on_date,
    )
    if inverse is not None:
        return Decimal(1) / Decimal(inverse["rate"])
    raise MissingRateError(f"No rate for this currency pair on or before {on_date.isoformat()}.")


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
    """Latest quote converting ``from_code`` into ``to_code`` on or before ``on_date``.

    Both currencies must be active. The stored direction wins over the
    inverse pair (``1 / rate``); a currency against itself is ``1``.
    Returns ``None`` when neither direction has a positive quote; the
    rate keeps its stored precision (callers quantize to their scale).
    """
    if from_code.upper() == to_code.upper():
        return Decimal(1)
    row = await connection.fetchrow(
        "select r.rate, upper(f.code) = upper($2) as direct"
        " from masterdata.currency_rate r"
        " join masterdata.currency f"
        "   on f.id = r.from_currency and f.tenant_id = r.tenant_id"
        " join masterdata.currency t"
        "   on t.id = r.to_currency and t.tenant_id = r.tenant_id"
        " where r.tenant_id = $1 and r.deleted_at is null"
        " and f.active and t.active"
        " and f.deleted_at is null and t.deleted_at is null"
        " and r.rate_date <= $4"
        " and ((upper(f.code) = upper($2) and upper(t.code) = upper($3))"
        "   or (upper(f.code) = upper($3) and upper(t.code) = upper($2)))"
        " order by (upper(f.code) = upper($2)) desc, r.rate_date desc,"
        " r.created_at desc limit 1",
        tenant_id,
        from_code,
        to_code,
        on_date,
    )
    if row is None:
        return None
    rate = Decimal(row["rate"])
    if rate <= 0:
        return None
    return rate if bool(row["direct"]) else Decimal(1) / rate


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
        currency: UUID,
        since: date,
        until: date,
    ) -> list[StoredRate]:
        """Rates of ``currency`` (see :func:`~erp_masterdata.rates.stored_rates`)."""
        return await stored_rates(
            connection, tenant_id=tenant_id, currency=currency, since=since, until=until
        )

    async def save_rate(
        self,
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
        """Create or replace a rate (see :func:`~erp_masterdata.rates.save_rate`)."""
        return await save_rate(
            connection,
            tenant_id=tenant_id,
            from_currency=from_currency,
            to_currency=to_currency,
            on_date=on_date,
            rate=rate,
            source=source,
            replaces=replaces,
        )

    async def remove_rate(
        self, connection: asyncpg.Connection, *, tenant_id: UUID, stored: StoredRate
    ) -> bool:
        """Remove a rate (see :func:`~erp_masterdata.rates.remove_rate`)."""
        return await remove_rate(connection, tenant_id=tenant_id, stored=stored)

    def round(
        self,
        amount: Decimal | str | int,
        *,
        decimal_places: int,
        rounding: str = "half_up",
    ) -> Decimal:
        """Round ``amount`` with a currency's rule (see :func:`round_currency`)."""
        return round_currency(amount, decimal_places=decimal_places, rounding=rounding)
