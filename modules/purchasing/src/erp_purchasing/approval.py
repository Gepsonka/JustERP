"""Who must approve an order: its value against the company's limit (issue #426).

The workflow compares two integers of the order, both in cents of the
company's base currency:

- ``approval_cents``: the lines with a positive amount, tax included. A
  negative line (a discount) lowers what the order costs, never who approves
  it: goods can be received line by line, without the discount.
- ``approval_limit_cents``: how much the Purchase Manager may approve, from
  Purchasing Settings. :data:`DIRECTOR_ONLY` when the value rests on an
  exchange rate nobody could check.

Workflow conditions see the serialized document, where decimals are strings,
so both are integers.

The base currency is the platform's one definition (``invoicing.invoices``:
Invoice Settings, the country pack, USD). An order in another currency needs
a rate. The latest quote in Master data fills an empty one and checks an
entered one; the buyer enters the rate, and a wrong one would lower the value.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal
from typing import Any, Final
from uuid import UUID

from erp_core import errors
from erp_core.countries import country_pack_for_tenant

from erp_purchasing.totals import CURRENCY_SERVICE, to_decimal

__all__ = [
    "DEFAULT_LIMIT",
    "DEFAULT_TOLERANCE",
    "DIRECTOR_ONLY",
    "SETTINGS",
    "Approval",
    "Settings",
    "base_currency",
    "limit_cents",
    "load_settings",
    "order_approval",
    "order_rate",
    "positive_total",
]

#: The settings entity that holds the limit.
SETTINGS: Final = "purchasing.PurchasingSettings"

#: What the Purchase Manager may approve while the company set no limit.
DEFAULT_LIMIT: Final = Decimal(100_000)

#: ``approval_limit_cents`` of an order only the Director approves: every value is above it.
DIRECTOR_ONLY: Final = -1

#: Largest value stored: JSON readers (the browser) keep integers exact up to here.
_MAX_CENTS: Final = 2**53 - 1

#: How far, in percent, an entered rate may be from the latest quote by default.
DEFAULT_TOLERANCE: Final = Decimal(10)

#: Exchange rates carry six decimals, like invoices and payments.
_RATE_QUANTUM: Final = Decimal("0.000001")

_INVOICES: Final = "invoicing.invoices"
_FALLBACK_CURRENCY: Final = "USD"


@dataclass(frozen=True, slots=True)
class Approval:
    """What the workflow compares, and the rate the value was converted at.

    An order in the base currency has no rate.
    """

    exchange_rate: Decimal | None
    approval_cents: int
    approval_limit_cents: int


@dataclass(frozen=True, slots=True)
class Settings:
    """What the company decides (:data:`SETTINGS`)."""

    limit_cents: int
    rate_tolerance: Decimal


def positive_total(lines: Iterable[Mapping[str, Any]], round_amount: Any) -> Decimal:
    """The lines with a positive amount, tax included, rounded as on the order."""
    total = Decimal(0)
    for line in lines:
        net = to_decimal(line["qty"]) * to_decimal(line.get("rate") or 0)
        if net > 0:
            total += round_amount(net)
            total += round_amount(net * to_decimal(line.get("tax_rate") or 0) / Decimal(100))
    return total


def _cents(value: Decimal) -> int:
    """Cents, a fraction counting as a whole one, capped at :data:`_MAX_CENTS`."""
    return int(min((value * 100).to_integral_value(rounding=ROUND_CEILING), Decimal(_MAX_CENTS)))


async def load_settings(connection: Any, *, tenant_id: UUID) -> Settings:
    """The company's Purchasing Settings, or the defaults.

    Read directly: whoever saves an order may not be allowed to read settings.
    """
    row = await connection.fetchrow(
        "SELECT approval_limit, rate_tolerance_percent FROM purchasing.purchasing_settings"
        " WHERE tenant_id = $1 AND deleted_at IS NULL",
        tenant_id,
    )
    if row is None:
        return Settings(limit_cents(None), DEFAULT_TOLERANCE)
    return Settings(limit_cents(row["approval_limit"]), to_decimal(row["rate_tolerance_percent"]))


def limit_cents(limit: Any) -> int:
    """A stored ``approval_limit`` in cents; the default when the company set none."""
    return int((DEFAULT_LIMIT if limit is None else to_decimal(limit)) * 100)


async def base_currency(ctx: Any, connection: Any, *, tenant_id: UUID) -> str:
    """The company's base currency, as Invoicing defines it."""
    if await ctx.features.available(_INVOICES):
        service = ctx.services.optional(_INVOICES)
        if service is not None:
            return str(
                await service.base_currency(
                    connection, tenant_id=tenant_id, services=ctx.services, features=ctx.features
                )
            )
    pack = await country_pack_for_tenant(
        connection, tenant_id=tenant_id, services=ctx.services, features=ctx.features
    )
    return str(pack.defaults.currency or _FALLBACK_CURRENCY) if pack else _FALLBACK_CURRENCY


async def _latest_quote(
    ctx: Any, connection: Any, *, tenant_id: UUID, currency: str, base: str
) -> Decimal | None:
    """Today's rate, whatever the order's date: the buyer chooses that date."""
    if not await ctx.features.available(CURRENCY_SERVICE):
        return None
    service = ctx.services.optional(CURRENCY_SERVICE)
    if service is None:
        return None
    quote = await service.quote(
        connection,
        tenant_id=tenant_id,
        from_code=currency,
        to_code=base,
        on_date=datetime.now(UTC).date(),
    )
    return None if quote is None else to_decimal(quote)


async def order_rate(
    ctx: Any,
    connection: Any,
    *,
    tenant_id: UUID,
    currency: str,
    base: str,
    entered: Any,
    tolerance: Decimal,
    carried_over: bool = False,
) -> tuple[Decimal | None, bool]:
    """The order's rate to the base currency, and whether a quote confirms it.

    ``carried_over``: nobody entered the rate on this document (an amendment
    copied it), so the latest quote replaces it. ``None`` for an order in the
    base currency. Refuses a missing rate without a quote to fill it, a rate that is not
    positive, and one more than ``tolerance`` percent from the latest quote.
    """
    if currency == base:
        return None, True
    quote = await _latest_quote(ctx, connection, tenant_id=tenant_id, currency=currency, base=base)
    if carried_over and quote is not None:
        entered = None
    if entered is None:
        if quote is None:
            raise _rate_error("missing_exchange_rate", currency=currency, base=base)
        # A tiny quote keeps its first digits instead of becoming zero.
        rate = quote.quantize(_RATE_QUANTUM, rounding=ROUND_HALF_UP)
        return (rate if rate > 0 else quote), True
    rate = to_decimal(entered)
    if not rate.is_finite() or rate <= 0:
        raise _rate_error("invalid_exchange_rate", currency=currency, base=base)
    if quote is None:
        return rate, False
    if abs(rate - quote) > quote * tolerance / 100:
        raise _rate_error(
            "implausible_exchange_rate",
            currency=currency,
            base=base,
            percent=f"{tolerance.normalize():f}",
            rate=f"{rate.normalize():f}",
            quote=f"{quote.quantize(_RATE_QUANTUM).normalize():f}",
        )
    return rate, True


def order_approval(
    total: Decimal, *, rate: Decimal | None, limit: int, rate_checked: bool
) -> Approval:
    """What the workflow compares for a positive ``total`` in the order's currency."""
    return Approval(
        exchange_rate=rate,
        approval_cents=_cents(total if rate is None else total * rate),
        approval_limit_cents=limit if rate_checked else DIRECTOR_ONLY,
    )


_RATE_MESSAGES: Final[Mapping[str, str]] = {
    "missing_exchange_rate": (
        "no exchange rate for {currency} to {base}: enter the rate on the order,"
        " or add a Currency Rate in Master data"
    ),
    "invalid_exchange_rate": "the {currency} to {base} exchange rate must be greater than zero",
    "implausible_exchange_rate": (
        "the exchange rate {rate} for {currency} to {base} is more than {percent}% away"
        " from the latest rate {quote}: correct it"
    ),
}


def _rate_error(kind: str, **params: str) -> errors.ValidationError:
    message = _RATE_MESSAGES[kind].format(**params)
    code = f"purchasing.error.{kind}"
    return errors.ValidationError(
        f"Invalid purchasing.PurchaseOrder document: {message}",
        field_errors=[{"field": "exchange_rate", "code": code, "message": message}],
        code=code,
        params=dict(params),
    )
