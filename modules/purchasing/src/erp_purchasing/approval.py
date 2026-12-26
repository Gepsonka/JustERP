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
entered one; the buyer enters the rate, and a low one would lower the value.
So the value goes by whichever of the two is higher.

An order counts as approved in ``Approved`` and in the stages a company adds
after it (:func:`approved_states`).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal
from typing import Any, Final
from uuid import UUID

from erp_core import errors
from erp_core.countries import country_pack_for_tenant
from erp_core.metadata.compiler import get_compiled_entity
from erp_core.sdk import EngineTransaction

from erp_purchasing.totals import CURRENCY_SERVICE, compute_order_totals, to_decimal

__all__ = [
    "APPROVED",
    "DEFAULT_LIMIT",
    "DEFAULT_TOLERANCE",
    "DIRECTOR_ONLY",
    "SETTINGS",
    "Approval",
    "OrderRate",
    "Settings",
    "approved_states",
    "base_currency",
    "limit_cents",
    "load_settings",
    "order_approval",
    "order_rate",
    "positive_total",
]

#: The workflow state an approval leads to.
APPROVED: Final = "Approved"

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
    """What the workflow compares, and the order's exchange rate.

    An order in the base currency has no rate. One in another currency without
    a rate has no value either: nobody can approve it.
    """

    exchange_rate: Decimal | None
    approval_cents: int | None
    approval_limit_cents: int


@dataclass(frozen=True, slots=True)
class OrderRate:
    """An order's rate to the base currency, and the latest quote that checked it."""

    rate: Decimal | None
    quote: Decimal | None


@dataclass(frozen=True, slots=True)
class Settings:
    """What the company decides (:data:`SETTINGS`)."""

    limit_cents: int
    rate_tolerance: Decimal


def positive_total(
    lines: Iterable[Mapping[str, Any]], round_amount: Callable[[Decimal], Decimal]
) -> Decimal:
    """The grand total of the lines with a positive amount.

    Without a negative line it is the order's own grand total: the approval
    goes by the amount people read on the order.
    """
    positive = [
        line for line in lines if to_decimal(line["qty"]) * to_decimal(line.get("rate") or 0) > 0
    ]
    return compute_order_totals(positive, round_amount).grand_total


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
    amended: bool = False,
) -> OrderRate | None:
    """The order's rate; ``None`` for an order in the base currency.

    ``amended``: the rate was copied from the cancelled original, perhaps
    against another base currency. Only the latest quote replaces it; without
    one the rate stays empty, and the buyer enters it before anything else.
    Refuses a missing rate without a quote to fill it, a rate that is not
    positive, and one more than ``tolerance`` percent from the latest quote.
    """
    if currency == base:
        return None
    quote = await _latest_quote(ctx, connection, tenant_id=tenant_id, currency=currency, base=base)
    if amended:
        if quote is None:
            return OrderRate(None, None)
        entered = None
    if entered is None:
        if quote is None:
            raise _rate_error("missing_exchange_rate", currency=currency, base=base)
        # A tiny quote keeps its first digits instead of becoming zero.
        rate = quote.quantize(_RATE_QUANTUM, rounding=ROUND_HALF_UP)
        return OrderRate(rate if rate > 0 else quote, quote)
    rate = to_decimal(entered)
    if not rate.is_finite() or rate <= 0:
        raise _rate_error("invalid_exchange_rate", currency=currency, base=base)
    if quote is None:
        return OrderRate(rate, None)
    if abs(rate - quote) > quote * tolerance / 100:
        raise _rate_error(
            "implausible_exchange_rate",
            currency=currency,
            base=base,
            percent=f"{tolerance.normalize():f}",
            rate=f"{rate.normalize():f}",
            quote=f"{quote.quantize(_RATE_QUANTUM).normalize():f}",
        )
    return OrderRate(rate, quote)


def order_approval(total: Decimal, *, rate: OrderRate | None, limit: int) -> Approval:
    """What the workflow compares for a positive ``total`` in the order's currency.

    The tolerance is for the supplier's rate, not for the limit: a rate below
    the latest quote does not lower the value.
    """
    if rate is None:
        return Approval(None, _cents(total), limit)
    if rate.rate is None:
        return Approval(None, None, DIRECTOR_ONLY)
    if rate.quote is None:
        return Approval(rate.rate, _cents(total * rate.rate), DIRECTOR_ONLY)
    return Approval(rate.rate, _cents(total * max(rate.rate, rate.quote)), limit)


async def approved_states(connection: Any, *, tenant_id: UUID) -> frozenset[str]:
    """The workflow states of an order that may be received and invoiced.

    :data:`APPROVED`, and the submitted states of the company's own workflow
    that a document reaches only through it. An invalid workflow adds none.
    """
    compiled, _ = await get_compiled_entity(
        EngineTransaction(connection, tenant_id=tenant_id),
        tenant_id=tenant_id,
        entity_key="purchasing.PurchaseOrder",
    )
    workflow: Any = compiled.workflow
    if not workflow or compiled.workflow_problem is not None:
        return frozenset({APPROVED})
    unapproved: set[str] = set()
    pending = [str(workflow["initial_state"])]
    while pending:
        state = pending.pop()
        if state == APPROVED or state in unapproved:
            continue
        unapproved.add(state)
        pending += [str(step["to"]) for step in workflow["transitions"] if step["from"] == state]
    submitted = {str(state["name"]) for state in workflow["states"] if state["docstatus"] == 1}
    return frozenset(submitted - unapproved) | {APPROVED}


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
