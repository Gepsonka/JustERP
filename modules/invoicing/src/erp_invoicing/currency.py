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

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Final, Literal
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
    "BaseCurrency",
    "base_currency",
    "currency_info",
    "currency_service",
    "fallback_base_currency",
    "quote_rate",
    "resolve_base_currency",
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


@dataclass(frozen=True, slots=True)
class BaseCurrency:
    """The base currency in force, and what decides it."""

    code: str
    source: Literal["settings", "company", "country_pack", "default"]
    #: The company whose currency or country decides, when one does.
    company: str | None = None

    @property
    def chosen(self) -> bool:
        """Whether somebody chose it: the USD default is nobody's choice."""
        return self.source != "default"


async def base_currency(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    services: Any = None,
    features: Any = None,
) -> str:
    """The code of :func:`resolve_base_currency`."""
    found = await resolve_base_currency(
        connection, tenant_id=tenant_id, services=services, features=features
    )
    return found.code


async def resolve_base_currency(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    services: Any = None,
    features: Any = None,
) -> BaseCurrency:
    """The tenant's effective ledger base currency.

    An explicit Invoice Settings value always wins. While the singleton
    stores no choice (the lazy row is born empty),
    :func:`fallback_base_currency` decides. The base currency names the
    currency the ledger's two-decimal legs are kept in; it never changes
    the ledger's fixed base scale. A posting stores it
    (:mod:`erp_invoicing.ledger_currency`); a submit reads it through
    :func:`~erp_invoicing.ledger_currency.book_base_currency`.
    """
    code = await connection.fetchval(
        "SELECT base_currency FROM invoicing.invoice_settings"
        " WHERE tenant_id = $1 AND deleted_at IS NULL",
        tenant_id,
    )
    explicit = valid_currency_code(code)
    if explicit is not None:
        return BaseCurrency(explicit, "settings")
    return await fallback_base_currency(
        connection, tenant_id=tenant_id, services=services, features=features
    )


async def fallback_base_currency(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    services: Any = None,
    features: Any = None,
) -> BaseCurrency:
    """The base currency while Invoice Settings names none.

    The oldest company decides, as it does for the country pack: with its
    own Currency, else with its country's (the order the exchange rates
    module uses). Then the documented USD default applies.
    """
    company = await connection.fetchrow(
        "SELECT company_name, currency FROM core.company"
        " WHERE tenant_id = $1 AND deleted_at IS NULL"
        " ORDER BY created_at, id LIMIT 1",
        tenant_id,
    )
    if company is None:
        return BaseCurrency(DEFAULT_BASE_CURRENCY, "default")
    name = str(company["company_name"])
    own = valid_currency_code(company["currency"])
    if own is not None and await _usable(
        connection, tenant_id=tenant_id, code=own, services=services, features=features
    ):
        return BaseCurrency(own, "company", name)
    if services is not None:
        pack = await country_pack_for_tenant(
            connection, tenant_id=tenant_id, services=services, features=features
        )
        code = valid_currency_code(pack.defaults.currency) if pack is not None else None
        if code is not None:
            return BaseCurrency(code, "country_pack", name)
    return BaseCurrency(DEFAULT_BASE_CURRENCY, "default")


async def _usable(
    connection: asyncpg.Connection, *, tenant_id: UUID, code: str, services: Any, features: Any
) -> bool:
    """Whether Master data, when enabled, has ``code`` as an active currency.

    The company form takes any three letters, and a posting must not fix a
    typing mistake as the currency of the books.
    """
    if await currency_service(features, services) is None:
        return True
    info = await currency_info(
        connection, tenant_id=tenant_id, features=features, code=code, services=services
    )
    return info is not None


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


def normalize_currency(value: object) -> str:
    """Uppercase ISO currency code, an empty value reading as the default."""
    return valid_currency_code(value) or DEFAULT_CURRENCY
