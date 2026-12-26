"""Invoice currency: rounding rules, base currency and exchange rates.

``masterdata.currency`` and the ``masterdata.CurrencyRate`` history are
an optional ``uses`` feature (``ARCHITECTURE.md`` §9.12): with Master
data enabled the invoice rounds with the currency's own places and rule
and resolves the posting-date quote; without it the module falls back to
two-place half-up rounding and requires the document's own rate for a
foreign currency. Nothing here imports ``erp_masterdata`` or reads its
tables: lookups go through the ``masterdata.currency`` service, behind
the feature check.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

import asyncpg
from erp_core.countries import country_pack_for_tenant
from erp_core.services import get_service_registry

from erp_invoicing.money import (
    DEFAULT_ROUNDING,
    ROUNDINGS,
    to_decimal,
)

__all__ = [
    "DEFAULT_CURRENCY",
    "base_currency",
    "currency_info",
    "currency_service",
    "fallback_base_currency",
    "quote_rate",
    "valid_currency_code",
]

#: Feature and service that own currencies and rates (``masterdata``).
CURRENCY_FEATURE: Final = "masterdata.currency"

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
    it never changes the ledger's fixed base scale. The first posting
    stores it (:mod:`erp_invoicing.ledger_currency`); a submit reads it
    through :func:`~erp_invoicing.ledger_currency.book_base_currency`.
    """
    code = await connection.fetchval(
        "SELECT base_currency FROM invoicing.invoice_settings"
        " WHERE tenant_id = $1 AND deleted_at IS NULL",
        tenant_id,
    )
    explicit = valid_currency_code(code)
    if explicit is not None:
        return explicit
    return await fallback_base_currency(
        connection, tenant_id=tenant_id, services=services, features=features
    )


async def fallback_base_currency(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    services: Any = None,
    features: Any = None,
) -> str:
    """The base currency while Invoice Settings names none."""
    if services is not None:
        pack = await country_pack_for_tenant(
            connection, tenant_id=tenant_id, services=services, features=features
        )
        if pack is not None:
            pack_code = valid_currency_code(pack.defaults.currency)
            if pack_code is not None:
                return pack_code
    return DEFAULT_BASE_CURRENCY


async def currency_service(features: Any, services: Any = None) -> Any | None:
    """The ``masterdata.currency`` service when the feature is on for the tenant.

    Services are per build (``services``: the caller's ``ctx.services``,
    else the process registry); the feature decides per tenant. ``None``
    means the documented fallback applies (two places half-up, the
    document's own rate).
    """
    if features is None or not await features.available(CURRENCY_FEATURE):
        return None
    registry = services if services is not None else get_service_registry()
    return registry.optional(CURRENCY_FEATURE)


async def currency_info(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    features: Any,
    code: str,
    services: Any = None,
) -> tuple[int, str] | None:
    """One currency's ``(decimal_places, rounding)``, or ``None`` when unknown.

    With ``masterdata.currency`` available, the currency service decides
    and an unknown or inactive code returns ``None`` (the caller refuses
    it: money must never round silently with the wrong rule). Without the
    feature the caller falls back to two places half-up.
    """
    service = await currency_service(features, services)
    if service is None:
        return None
    rules = await service.active_currencies(connection, tenant_id=tenant_id, codes=[code])
    rule = rules.get(code.strip().upper())
    if rule is None:
        return None
    rounding = str(rule.rounding)
    return (int(rule.decimal_places), rounding if rounding in ROUNDINGS else DEFAULT_ROUNDING)


async def quote_rate(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    features: Any,
    from_code: str,
    to_code: str,
    on_date: date,
    services: Any = None,
) -> Decimal | None:
    """Latest stored quote converting ``from_code`` to ``to_code``.

    Returns ``None`` when Master data is unavailable, the pair has no
    quote on or before ``on_date``, or either currency is inactive (the
    currency service's ``quote``: the stored direction wins, the inverse
    pair otherwise). The quote is not rounded (rounding applies to
    amounts); the returned rate is quantized to the six decimals the
    ledger accepts.
    """
    if from_code == to_code:
        return Decimal(1)
    service = await currency_service(features, services)
    if service is None:
        return None
    quote = await service.quote(
        connection, tenant_id=tenant_id, from_code=from_code, to_code=to_code, on_date=on_date
    )
    if quote is None:
        return None
    rate = to_decimal(quote)
    if rate <= 0:
        return None
    return rate.quantize(Decimal(1).scaleb(-RATE_PLACES), rounding="ROUND_HALF_UP")
