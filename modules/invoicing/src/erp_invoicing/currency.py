"""Invoice currency: rounding rules, base currency and exchange rates.

``masterdata.currency`` and the ``masterdata.CurrencyRate`` history are
an optional ``uses`` feature (``ARCHITECTURE.md`` §9.12): with Master
data enabled the invoice rounds with the currency's own places and rule
and resolves the posting-date quote; without it the module falls back to
two-place half-up rounding and requires the document's own rate for a
foreign currency. Nothing here imports ``erp_masterdata`` — the module
is absent from builds that do not list it, so the queries stay behind
the feature check.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

import asyncpg
from erp_core.countries import country_pack_for_tenant

from erp_invoicing.money import (
    DEFAULT_PLACES,
    DEFAULT_ROUNDING,
    ROUNDINGS,
    to_decimal,
)

__all__ = [
    "DEFAULT_CURRENCY",
    "base_currency",
    "currency_info",
    "quote_rate",
    "valid_currency_code",
]

#: Currency a new document starts in when it names none (metadata default too).
DEFAULT_CURRENCY: Final = "USD"
DEFAULT_BASE_CURRENCY: Final = DEFAULT_CURRENCY

#: ISO-4217 code shape (three uppercase letters).
_CODE_LENGTH: Final = 3


def valid_currency_code(value: object) -> str | None:
    """Normalize an ISO-4217 code (uppercase, three letters) or ``None``."""
    text = str(value).strip().upper() if value is not None else ""
    if len(text) != _CODE_LENGTH or not text.isalpha() or not text.isascii():
        return None
    return text


#: Stored exchange-rate scale (the ledger's posting rule allows six).
RATE_PLACES: Final = 6


async def base_currency(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    services: Any = None,
    features: Any = None,
) -> str:
    """The tenant's effective ledger base currency.

    An explicit Invoice Settings value always wins. While the singleton
    stores no choice (the lazy row is born empty), the enabled country
    pack's currency is used, then the documented USD fallback. The base
    currency names the currency the ledger's two-decimal legs are kept in;
    it never changes the ledger's fixed base scale.
    """
    code = await connection.fetchval(
        "SELECT base_currency FROM invoicing.invoice_settings"
        " WHERE tenant_id = $1 AND deleted_at IS NULL",
        tenant_id,
    )
    explicit = valid_currency_code(code)
    if explicit is not None:
        return explicit
    if services is not None:
        pack = await country_pack_for_tenant(
            connection, tenant_id=tenant_id, services=services, features=features
        )
        if pack is not None:
            pack_code = valid_currency_code(pack.defaults.currency)
            if pack_code is not None:
                return pack_code
    return DEFAULT_BASE_CURRENCY


async def currency_info(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    features: Any,
    code: str,
) -> tuple[int, str] | None:
    """One currency's ``(decimal_places, rounding)``, or ``None`` when unknown.

    With ``masterdata.currency`` available, the currency row decides and
    an unknown or inactive code returns ``None`` (the caller refuses it:
    money must never round silently with the wrong rule). Without the
    feature — or while its table is missing — the caller falls back to
    two places half-up.
    """
    if features is not None and await features.available("masterdata.currency"):
        # Savepoint: a missing table mid-request must not abort the request
        # transaction (the accounting `currency_places` pattern).
        try:
            async with connection.transaction():
                row = await connection.fetchrow(
                    "SELECT decimal_places, rounding FROM masterdata.currency"
                    " WHERE tenant_id = $1 AND upper(code) = upper($2)"
                    " AND active AND deleted_at IS NULL",
                    tenant_id,
                    code,
                )
        except asyncpg.UndefinedTableError:
            return None
        if row is None:
            return None
        try:
            places = int(row["decimal_places"])
            rounding = str(row["rounding"] or DEFAULT_ROUNDING)
        except (TypeError, ValueError):
            return (DEFAULT_PLACES, DEFAULT_ROUNDING)
        return (places, rounding if rounding in ROUNDINGS else DEFAULT_ROUNDING)
    return None


async def quote_rate(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    features: Any,
    from_code: str,
    to_code: str,
    on_date: date,
) -> Decimal | None:
    """Latest stored quote converting ``from_code`` to ``to_code``.

    Returns ``None`` when Master data is unavailable, the pair has no
    quote on or before ``on_date``, or either currency is inactive. The
    stored direction wins; the inverse pair is used otherwise. The quote
    is not rounded (rounding applies to amounts); the returned rate is
    quantized to the six decimals the ledger accepts.
    """
    if from_code == to_code:
        return Decimal(1)
    if features is None or not await features.available("masterdata.currency"):
        return None
    # Savepoint: see `currency_info`; the feature is on, but a table that
    # vanishes mid-request must not abort the document transaction.
    try:
        async with connection.transaction():
            row = await connection.fetchrow(
                "SELECT r.rate, upper(f.code) = upper($2) AS direct"
                " FROM masterdata.currency_rate r"
                " JOIN masterdata.currency f"
                "   ON f.id = r.from_currency AND f.tenant_id = r.tenant_id"
                " JOIN masterdata.currency t"
                "   ON t.id = r.to_currency AND t.tenant_id = r.tenant_id"
                " WHERE r.tenant_id = $1 AND r.deleted_at IS NULL"
                " AND f.active AND t.active"
                " AND f.deleted_at IS NULL AND t.deleted_at IS NULL"
                " AND r.rate_date <= $4"
                " AND ((upper(f.code) = upper($2) AND upper(t.code) = upper($3))"
                "   OR (upper(f.code) = upper($3) AND upper(t.code) = upper($2)))"
                " ORDER BY (upper(f.code) = upper($2)) DESC, r.rate_date DESC,"
                " r.created_at DESC LIMIT 1",
                tenant_id,
                from_code,
                to_code,
                on_date,
            )
    except asyncpg.UndefinedTableError:
        return None
    if row is None:
        return None
    rate = to_decimal(row["rate"])
    if rate <= 0:
        return None
    if not bool(row["direct"]):
        rate = Decimal(1) / rate
    return rate.quantize(Decimal(1).scaleb(-RATE_PLACES), rounding="ROUND_HALF_UP")
