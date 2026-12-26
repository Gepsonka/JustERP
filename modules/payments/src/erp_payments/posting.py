"""Payment posting: validate, build and post the ledger voucher (issue #61).

Submitting a payment posts one balanced ``accounting.GLEntry`` voucher
through the ``accounting.posting`` registry service (plain mappings —
this module never imports ``erp_accounting``, ``ARCHITECTURE.md`` §9.11)
and moves each allocated invoice's outstanding amount through the
``invoicing.invoices`` service. Cancelling appends reversals and restores
the outstanding amounts in the same transaction.

A Receive payment debits the bank/cash account and credits each invoice's
receivable at the invoice's own base amount, crediting the advance
account for any remainder. A Pay payment debits each payable and the
advance account, then credits the bank/cash account. When the payment
rate differs from the invoice rate the base difference goes to the
configured exchange gain/loss account, so the party control account
returns to zero when an invoice is fully paid. The base total is
distributed across allocation legs in smallest units, so the voucher
always balances to the cent.

All functions take the request transaction's connection and never
commit: a refusal rolls the whole submit/cancel back.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

import asyncpg
from erp_core import errors
from erp_core.ledger import reverse_entries

from erp_payments.currency import DEFAULT_CURRENCY, stored_rate, valid_currency_code
from erp_payments.documents import (
    ADVANCE_ACCOUNT,
    EXCHANGE_GAIN_LOSS_ACCOUNT,
    INVOICE_ENTITIES,
    INVOICE_SERVICE,
    PAY,
    PAYMENT_ENTRY,
    RECEIVE,
    accounts_service,
    allocation_rows,
    load_allocations,
    load_payment,
    load_settings,
    to_date,
    validate_account,
)
from erp_payments.money import (
    BASE_PLACES,
    DEFAULT_PLACES,
    DEFAULT_ROUNDING,
    MAX_AMOUNT,
    allocate_cents,
    round_money,
    to_decimal,
)

__all__ = [
    "INVOICE_SERVICE",
    "POSTING_SERVICE",
    "AllocationPlan",
    "PaymentPlan",
    "PostingLeg",
    "post_payment",
    "prepare_payment",
    "reverse_payment",
]

#: Services the accounting and invoicing modules provide (§10.7).
POSTING_SERVICE: Final = "accounting.posting"

#: Seeded chart account used when Payment Settings names no exchange account.
EXCHANGE_FALLBACK_CODE: Final = "5400"

#: Payment accounts are real money accounts; advances are clearing accounts.
PAYMENT_ACCOUNT_TYPES: Final = ("bank", "cash")
ADVANCE_ROOT_TYPES: Final = ("Asset", "Liability")
ADVANCE_ACCOUNT_TYPES: Final = ("none", "bank", "cash")


@dataclass(frozen=True, slots=True)
class PostingLeg:
    """One voucher leg (base amount, plus transaction detail on party legs)."""

    account: UUID
    debit: Decimal = Decimal(0)
    credit: Decimal = Decimal(0)
    transaction_currency: str | None = None
    transaction_amount: Decimal | None = None
    exchange_rate: Decimal | None = None
    party_type: str | None = None
    party: str | None = None
    remarks: str | None = None


@dataclass(frozen=True, slots=True)
class AllocationPlan:
    """One invoice settled by the payment."""

    invoice_entity: str
    invoice_id: UUID
    invoice_name: str
    amount: Decimal
    account: UUID
    invoice_base_amount: Decimal
    invoice_leg_cents: int
    adjustment_cents: int
    fx_cents: int
    invoice_rate: Decimal


@dataclass(frozen=True, slots=True)
class PaymentPlan:
    """Everything the submit path needs to post one payment."""

    payment_id: UUID
    payment_name: str
    payment_type: str
    posting_date: date
    party: str
    currency: str
    base_currency: str
    exchange_rate: Decimal
    amount: Decimal
    unallocated_amount: Decimal
    allocations: tuple[AllocationPlan, ...]
    legs: tuple[PostingLeg, ...]


def _payment_name(header: dict[str, Any], payment_id: UUID) -> str:
    """The payment's display name (falls back to its id for malformed rows)."""
    value = header.get("name")
    return str(value) if value is not None else str(payment_id)


def _cents(amount: Decimal, *, rate: Decimal) -> int:
    """Convert a transaction amount to base-currency smallest units."""
    base = round_money(amount * rate, places=BASE_PLACES, rounding="half_up")
    return int(base * (10**BASE_PLACES))


def _base_cents(amount: Decimal) -> int:
    """Convert an already-base amount to smallest units (half-up)."""
    return int(round_money(amount, places=BASE_PLACES, rounding="half_up") * (10**BASE_PLACES))


def _check_places(value: Decimal, *, places: int, field: str) -> None:
    """Refuse an amount with more decimals than its currency carries."""
    exponent = value.as_tuple().exponent
    if not isinstance(exponent, int) or -exponent > places:
        raise errors.ValidationError(
            f"Invalid payment: {field} carries more than {places} decimal places",
            field_errors=[{"field": field, "message": f"at most {places} decimal places"}],
        )


def _sided_leg(
    account: UUID,
    cents: int,
    *,
    side: int,
    remarks: str | None = None,
    party_type: str | None = None,
    party: str | None = None,
    transaction_currency: str | None = None,
    transaction_amount: Decimal | None = None,
    exchange_rate: Decimal | None = None,
) -> PostingLeg | None:
    """Build one leg; ``side`` is +1 for debit, -1 for credit, 0 drops it."""
    if cents == 0:
        return None
    base = Decimal(abs(cents)) / (10**BASE_PLACES)
    debit = base if side > 0 else Decimal(0)
    credit = base if side < 0 else Decimal(0)
    return PostingLeg(
        account=account,
        debit=debit,
        credit=credit,
        transaction_currency=transaction_currency,
        transaction_amount=transaction_amount,
        exchange_rate=exchange_rate,
        party_type=party_type,
        party=party,
        remarks=remarks,
    )


async def _validate_header(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    payment_id: UUID,
) -> tuple[dict[str, Any], str, str, Decimal, str, date]:
    """Load and validate the draft header; return the normalized fields."""
    header = await load_payment(connection, tenant_id=tenant_id, payment_id=payment_id)
    if int(header["docstatus"]) != 0:
        raise errors.ValidationError(
            f"{PAYMENT_ENTRY} {payment_id} is not a draft and cannot be submitted",
            field_errors=[{"field": "docstatus", "message": "only drafts can be submitted"}],
        )
    payment_type = str(header["payment_type"])
    if payment_type not in (RECEIVE, PAY):
        raise errors.ValidationError(
            f"Invalid {PAYMENT_ENTRY} document: unknown payment type",
            field_errors=[{"field": "payment_type", "message": "choose Receive or Pay"}],
        )
    party = str(header["party"]).strip()
    if not party:
        raise errors.ValidationError(
            f"Invalid {PAYMENT_ENTRY} document: the party is required",
            field_errors=[{"field": "party", "message": "choose a customer or supplier"}],
        )
    amount = to_decimal(header["amount"])
    if not amount.is_finite() or amount <= 0 or amount >= MAX_AMOUNT:
        raise errors.ValidationError(
            f"Invalid {PAYMENT_ENTRY} document: the amount is out of range",
            field_errors=[
                {
                    "field": "amount",
                    "code": "payments.error.amount_not_positive",
                    "message": "must be greater than zero",
                }
            ],
            code="payments.error.amount_not_positive",
        )
    currency = valid_currency_code(header["currency_code"])
    if currency is None:
        raise errors.ValidationError(
            f"Invalid {PAYMENT_ENTRY} document: the currency code is not ISO 4217",
            field_errors=[{"field": "currency_code", "message": "must be three uppercase letters"}],
        )
    posting_date = to_date(header["posting_date"])
    return header, payment_type, party, amount, currency, posting_date


async def _currency_places(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    service: Any,
    features: Any,
    currency: str,
    amount: Decimal,
    services: Any = None,
) -> int:
    """Resolve and validate the payment currency's decimal places."""
    info = await service.currency_info(
        connection, tenant_id=tenant_id, features=features, code=currency, services=services
    )
    if info is None:
        if features is not None and await features.available("masterdata.currency"):
            raise errors.ValidationError(
                f"Invalid {PAYMENT_ENTRY} document: unknown currency {currency}",
                field_errors=[{"field": "currency_code", "message": "no active currency"}],
            )
        places, _rounding = DEFAULT_PLACES, DEFAULT_ROUNDING
    else:
        places, _rounding = info
    _check_places(amount, places=places, field="amount")
    return places


async def _resolve_rate(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    service: Any,
    features: Any,
    header: dict[str, Any],
    currency: str,
    base: str,
    posting_date: date,
    services: Any = None,
) -> Decimal:
    """Resolve the payment-to-base rate, using the service's quote seam.

    A rate stated against another base currency is no rate in this one (#443).
    """
    rate = stored_rate(header.get("exchange_rate"))
    stated = valid_currency_code(header.get("base_currency"))
    if currency == base:
        return Decimal(1)
    if rate is not None and stated == base:
        return rate
    quote = await service.quote_rate(
        connection,
        tenant_id=tenant_id,
        features=features,
        from_code=currency,
        to_code=base,
        on_date=posting_date,
        services=services,
    )
    if quote is None and rate is not None and stated != currency:
        raise errors.ValidationError(
            f"Invalid {PAYMENT_ENTRY} document: the exchange rate {rate.normalize():f} was entered"
            f" while the base currency was {stated}, and it is {base} now",
            field_errors=[
                {
                    "field": "exchange_rate",
                    "code": "payments.error.rate_other_base",
                    "message": "entered against another base currency",
                }
            ],
            code="payments.error.rate_other_base",
            params={
                "rate": f"{rate.normalize():f}",
                "stated": str(stated),
                "currency": currency,
                "base": base,
            },
        )
    if quote is None:
        raise errors.ValidationError(
            f"Invalid {PAYMENT_ENTRY} document: no exchange rate for {currency} to {base}",
            field_errors=[
                {
                    "field": "exchange_rate",
                    "message": "provide the rate or add a Currency Rate for the posting date",
                }
            ],
        )
    return Decimal(str(quote))


async def _validate_bank_account(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    header: dict[str, Any],
    payment_account: UUID,
    currency: str,
) -> None:
    """Validate the optional bank master against the payment account."""
    bank_account = header.get("bank_account")
    if bank_account is None:
        return
    bank = await connection.fetchrow(
        "SELECT account, upper(currency_code) AS currency_code, active"
        " FROM payments.bank_account"
        " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
        UUID(str(bank_account)),
        tenant_id,
    )
    if bank is None:
        raise errors.ValidationError(
            "Invalid payment: the bank account is unknown in this tenant",
            field_errors=[{"field": "bank_account", "message": "unknown bank account"}],
        )
    if not bool(bank["active"]):
        raise errors.ValidationError(
            "Invalid payment: the bank account is inactive",
            field_errors=[{"field": "bank_account", "message": "enable the bank account"}],
        )
    if UUID(str(bank["account"])) != payment_account:
        raise errors.ValidationError(
            "Invalid payment: the bank account uses another ledger account",
            field_errors=[
                {
                    "field": "bank_account",
                    "message": "must link the selected payment account",
                }
            ],
        )
    if str(bank["currency_code"]) != currency:
        raise errors.ValidationError(
            "Invalid payment: the bank account currency differs",
            field_errors=[{"field": "bank_account", "message": f"must be kept in {currency}"}],
        )


async def _settled_base(
    connection: asyncpg.Connection, *, tenant_id: UUID, invoice_ids: Sequence[UUID]
) -> dict[UUID, int]:
    """Base cents already settled on each invoice by submitted payments."""
    if not invoice_ids:
        return {}
    rows = await connection.fetch(
        "SELECT pa.invoice, COALESCE(SUM(pa.invoice_base_amount), 0) AS settled"
        " FROM payments.payment_allocation pa"
        " JOIN payments.payment_entry pe"
        "   ON pe.id = pa.parent_id AND pe.tenant_id = pa.tenant_id"
        " WHERE pa.tenant_id = $1 AND pa.invoice = ANY($2::uuid[])"
        " AND pe.docstatus = 1 AND pe.deleted_at IS NULL AND pa.deleted_at IS NULL"
        " GROUP BY pa.invoice",
        tenant_id,
        list(invoice_ids),
    )
    return {UUID(str(row["invoice"])): _base_cents(to_decimal(row["settled"])) for row in rows}


def _check_allocation_envelope(
    rows: Sequence[Any], *, amount: Decimal, payment_type: str
) -> Decimal:
    """Refuse a draft whose allocations exceed the amount or wrong invoice type."""
    total_allocated = sum((item.amount for item in rows), Decimal(0))
    if total_allocated > amount:
        raise errors.ValidationError(
            "Invalid payment: allocations exceed the payment amount",
            field_errors=[
                {
                    "field": "allocations",
                    "code": "payments.error.allocation_exceeds_payment",
                    "message": "allocated more than the payment amount",
                }
            ],
        )
    expected_label = "Sales Invoice" if payment_type == RECEIVE else "Purchase Invoice"
    if any(item.invoice_type != expected_label for item in rows):
        raise errors.ValidationError(
            f"Invalid payment: a {payment_type} payment allocates {expected_label}s",
            field_errors=[{"field": "allocations", "message": f"choose {expected_label} rows"}],
        )
    return total_allocated


async def validate_draft_allocation_totals(
    connection: asyncpg.Connection, *, tenant_id: UUID, payment_id: UUID
) -> None:
    """Early draft-write guard shared by create/update and submit.

    Child rows land after the parent insert, so the create path calls this
    from ``after_insert``; updates already have their rows. The submit path
    keeps its own check under invoice locks.
    """
    header = await load_payment(connection, tenant_id=tenant_id, payment_id=payment_id)
    rows = allocation_rows(
        await load_allocations(connection, tenant_id=tenant_id, payment_id=payment_id)
    )
    _check_allocation_envelope(
        rows, amount=to_decimal(header["amount"]), payment_type=str(header["payment_type"])
    )


async def _plan_allocations(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    service: Any,
    payment_id: UUID,
    payment_type: str,
    party: str,
    amount: Decimal,
    currency: str,
    rate: Decimal,
    base: str,
    places: int,
    services: Any = None,
) -> tuple[tuple[AllocationPlan, ...], Decimal]:
    """Lock invoices, validate allocations and return the settled plans."""
    rows = allocation_rows(
        await load_allocations(connection, tenant_id=tenant_id, payment_id=payment_id)
    )
    ids = [item.invoice_id for item in rows]
    if len(ids) != len(set(ids)):
        raise errors.ValidationError(
            "Invalid payment: an invoice is allocated twice",
            field_errors=[{"field": "allocations", "message": "each invoice may appear once"}],
        )
    total_allocated = _check_allocation_envelope(rows, amount=amount, payment_type=payment_type)
    for index, item in enumerate(rows):
        _check_places(
            item.amount,
            places=places,
            field=f"allocations[{index}].allocated_amount",
        )
    if not rows:
        return (), amount
    locked = await service.lock_invoices(
        connection,
        tenant_id=tenant_id,
        invoices=[(INVOICE_ENTITIES[item.invoice_type], item.invoice_id) for item in rows],
    )
    settled = await _settled_base(connection, tenant_id=tenant_id, invoice_ids=ids)
    plans: list[AllocationPlan] = []
    payment_party = party.casefold()
    allocated_cents = _cents(total_allocated, rate=rate)
    shares = allocate_cents([item.amount for item in rows], allocated_cents)
    for index, (item, share) in enumerate(zip(rows, shares, strict=True)):
        entity = INVOICE_ENTITIES[item.invoice_type]
        invoice = locked[(entity, item.invoice_id)]
        if int(invoice["docstatus"]) != 1:
            raise errors.ValidationError(
                f"Invalid payment: {invoice['name']} is not a submitted invoice",
                field_errors=[
                    {
                        "field": f"allocations[{index}].invoice",
                        "message": "only submitted invoices can receive payments",
                    }
                ],
            )
        if valid_currency_code(invoice["currency_code"]) != currency:
            raise errors.ValidationError(
                f"Invalid payment: {invoice['name']} is in another currency",
                field_errors=[
                    {
                        "field": f"allocations[{index}].invoice",
                        "message": "the invoice and the payment must share a currency",
                    }
                ],
            )
        booked = valid_currency_code(invoice["base_currency"])
        if booked != base:
            raise errors.ValidationError(
                f"Invalid payment: {invoice['name']} was booked while the base currency was"
                f" {booked}, and it is {base} now, so it cannot be settled. Cancel the invoice"
                f" and enter it again, so that it is booked in {base}.",
                field_errors=[
                    {
                        "field": f"allocations[{index}].invoice",
                        "code": "payments.error.invoice_other_base",
                        "message": "booked in another base currency",
                    }
                ],
                code="payments.error.invoice_other_base",
                params={"invoice": str(invoice["name"]), "booked": booked, "base": base},
            )
        if str(invoice["party"]).strip().casefold() != payment_party:
            raise errors.ValidationError(
                f"Invalid payment: {invoice['name']} belongs to another party",
                field_errors=[
                    {
                        "field": f"allocations[{index}].invoice",
                        "message": "the invoice and the payment must share a party",
                    }
                ],
            )
        outstanding = to_decimal(invoice["outstanding_amount"])
        if item.amount > outstanding:
            raise errors.ValidationError(
                f"Invalid payment: {invoice['name']} is only {outstanding} outstanding",
                field_errors=[
                    {
                        "field": f"allocations[{index}].allocated_amount",
                        "code": "payments.error.allocation_exceeds_outstanding",
                        "message": "allocated more than the invoice outstanding amount",
                    }
                ],
            )
        ledger = await service.party_ledger(
            connection,
            tenant_id=tenant_id,
            entity=entity,
            invoice_id=item.invoice_id,
            services=services,
        )
        invoice_rate = stored_rate(invoice.get("exchange_rate")) or Decimal(1)
        invoice_total_cents = _base_cents(to_decimal(ledger["base_amount"]))
        settled_cents = settled.get(item.invoice_id, 0)
        invoice_leg_cents = _cents(item.amount, rate=invoice_rate)
        closes_invoice = item.amount == outstanding
        adjustment_cents = 0
        if closes_invoice:
            remaining = max(invoice_total_cents - settled_cents, 0)
            adjustment_cents = remaining - invoice_leg_cents
        invoice_base_cents = invoice_leg_cents + adjustment_cents
        fx_cents = share - invoice_base_cents
        plans.append(
            AllocationPlan(
                invoice_entity=entity,
                invoice_id=item.invoice_id,
                invoice_name=str(invoice["name"]),
                amount=item.amount,
                account=UUID(str(ledger["account"])),
                invoice_base_amount=Decimal(invoice_base_cents) / (10**BASE_PLACES),
                invoice_leg_cents=invoice_leg_cents,
                adjustment_cents=adjustment_cents,
                fx_cents=fx_cents,
                invoice_rate=invoice_rate,
            )
        )
    return tuple(plans), amount - total_allocated


async def _resolve_accounts(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    header: dict[str, Any],
    currency: str,
    unallocated: Decimal,
    need_exchange: bool,
    services: Any = None,
) -> tuple[UUID, UUID | None, UUID | None]:
    """Resolve and validate the payment, advance and FX accounts."""
    payment_account = UUID(str(header["payment_account"]))
    await validate_account(
        connection,
        tenant_id=tenant_id,
        account_id=payment_account,
        field="payment_account",
        currency=currency,
        account_types=PAYMENT_ACCOUNT_TYPES,
        services=services,
    )
    await _validate_bank_account(
        connection,
        tenant_id=tenant_id,
        header=header,
        payment_account=payment_account,
        currency=currency,
    )
    settings = await load_settings(connection, tenant_id=tenant_id)
    advance = settings[ADVANCE_ACCOUNT]
    exchange = settings[EXCHANGE_GAIN_LOSS_ACCOUNT]
    if unallocated > 0:
        if advance is None:
            raise errors.ValidationError(
                f"Invalid {PAYMENT_ENTRY} document: it has an unallocated amount",
                field_errors=[
                    {
                        "field": ADVANCE_ACCOUNT,
                        "message": "choose an advance/clearing account in Payment Settings",
                    }
                ],
            )
        await validate_account(
            connection,
            tenant_id=tenant_id,
            account_id=advance,
            field=ADVANCE_ACCOUNT,
            root_types=ADVANCE_ROOT_TYPES,
            account_types=ADVANCE_ACCOUNT_TYPES,
            services=services,
        )
    if exchange is None and need_exchange:
        exchange = await accounts_service(services).first_leaf(
            connection,
            tenant_id=tenant_id,
            account_code=EXCHANGE_FALLBACK_CODE,
            system_only=True,
        )
    if exchange is not None and need_exchange:
        await validate_account(
            connection,
            tenant_id=tenant_id,
            account_id=exchange,
            field=EXCHANGE_GAIN_LOSS_ACCOUNT,
            root_types=("Income", "Expense"),
            services=services,
        )
    return payment_account, advance, exchange


def _build_legs(
    *,
    plan: PaymentPlan,
    payment_account: UUID,
    advance_account: UUID | None,
    exchange_account: UUID | None,
    total_base_cents: int,
    allocated_cents: int,
    payment_name: str,
) -> tuple[PostingLeg, ...]:
    """Build balanced legs from a signed direction and the allocation cents."""
    receive = plan.payment_type == RECEIVE
    bank_side = 1 if receive else -1
    party_side = -bank_side
    party_type = "Customer" if receive else "Supplier"
    legs: list[PostingLeg] = []
    for item in plan.allocations:
        invoice_leg = item.invoice_leg_cents
        adjustment = item.adjustment_cents
        fx = item.fx_cents
        exchange_rate = None if plan.currency == plan.base_currency else item.invoice_rate
        txn_currency = None if plan.currency == plan.base_currency else plan.currency
        leg = _sided_leg(
            item.account,
            invoice_leg,
            side=party_side,
            remarks=item.invoice_name,
            party_type=party_type,
            party=plan.party,
            transaction_currency=txn_currency,
            transaction_amount=None if txn_currency is None else item.amount,
            exchange_rate=exchange_rate,
        )
        if leg is not None:
            legs.append(leg)
        adjustment_leg = _sided_leg(
            item.account,
            adjustment,
            side=party_side if adjustment > 0 else bank_side,
            remarks=item.invoice_name,
            party_type=party_type,
            party=plan.party,
        )
        if adjustment_leg is not None:
            legs.append(adjustment_leg)
        if fx != 0:
            if exchange_account is None:
                raise errors.ValidationError(
                    f"Invalid {PAYMENT_ENTRY} document: it has an exchange difference",
                    field_errors=[
                        {
                            "field": EXCHANGE_GAIN_LOSS_ACCOUNT,
                            "message": "choose an exchange gain/loss account in Payment Settings",
                        }
                    ],
                )
            fx_leg = _sided_leg(
                exchange_account,
                abs(fx),
                side=party_side if fx > 0 else bank_side,
                remarks=f"{payment_name} {item.invoice_name}",
            )
            if fx_leg is not None:
                legs.append(fx_leg)
    remainder = total_base_cents - allocated_cents
    if remainder > 0:
        if advance_account is None:  # pragma: no cover - guarded in validation
            raise errors.IntegrationError("advance account vanished after validation")
        advance_leg = _sided_leg(
            advance_account,
            remainder,
            side=party_side,
            remarks=payment_name,
        )
        if advance_leg is not None:
            legs.append(advance_leg)
    txn_currency = None if plan.currency == plan.base_currency else plan.currency
    bank_leg = _sided_leg(
        payment_account,
        total_base_cents,
        side=bank_side,
        remarks=payment_name,
        transaction_currency=txn_currency,
        transaction_amount=None if txn_currency is None else plan.amount,
        exchange_rate=None if txn_currency is None else plan.exchange_rate,
    )
    if bank_leg is not None:
        legs.append(bank_leg)
    debit = sum((leg.debit for leg in legs), Decimal(0))
    credit = sum((leg.credit for leg in legs), Decimal(0))
    if debit != credit:
        raise errors.IntegrationError(
            f"payment {plan.payment_id} built an unbalanced voucher ({debit} vs {credit})"
        )
    return tuple(legs)


async def prepare_payment(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    payment_id: UUID,
    features: Any,
    services: Any,
) -> PaymentPlan:
    """Validate a draft payment and build its posting plan (submit path).

    Locks every allocated invoice through the invoicing service before
    checking the outstanding amounts, so two concurrent payments against
    the same invoice cannot both succeed. A refusal happens before
    anything posts.
    """
    service = services.optional(INVOICE_SERVICE) if services is not None else None
    if service is None:
        raise errors.ValidationError(
            "Payment cannot be submitted: the invoicing service is unavailable",
            field_errors=[{"field": "docstatus", "message": "enable the Invoicing module first"}],
        )
    header, payment_type, party, amount, currency, posting_date = await _validate_header(
        connection, tenant_id=tenant_id, payment_id=payment_id
    )
    places = await _currency_places(
        connection,
        tenant_id=tenant_id,
        service=service,
        features=features,
        currency=currency,
        amount=amount,
        services=services,
    )
    base = valid_currency_code(
        # Held to the end of the posting: it cannot change under these amounts.
        await service.book_base_currency(
            connection, tenant_id=tenant_id, services=services, features=features
        )
    )
    if base is None:
        base = DEFAULT_CURRENCY
    rate = await _resolve_rate(
        connection,
        tenant_id=tenant_id,
        service=service,
        features=features,
        header=header,
        currency=currency,
        base=base,
        posting_date=posting_date,
        services=services,
    )
    allocations, unallocated = await _plan_allocations(
        connection,
        tenant_id=tenant_id,
        service=service,
        payment_id=payment_id,
        payment_type=payment_type,
        party=party,
        amount=amount,
        currency=currency,
        rate=rate,
        base=base,
        places=places,
        services=services,
    )
    payment_account, advance, exchange = await _resolve_accounts(
        connection,
        tenant_id=tenant_id,
        header=header,
        currency=currency,
        unallocated=unallocated,
        need_exchange=any(item.fx_cents != 0 for item in allocations),
        services=services,
    )
    total_base_cents = _cents(amount, rate=rate)
    allocated_cents = _cents(amount - unallocated, rate=rate)
    payment_name = _payment_name(header, payment_id)
    partial = PaymentPlan(
        payment_id=payment_id,
        payment_name=payment_name,
        payment_type=payment_type,
        posting_date=posting_date,
        party=party,
        currency=currency,
        base_currency=base,
        exchange_rate=rate,
        amount=amount,
        unallocated_amount=unallocated,
        allocations=allocations,
        legs=(),
    )
    legs = _build_legs(
        plan=partial,
        payment_account=payment_account,
        advance_account=advance,
        exchange_account=exchange,
        total_base_cents=total_base_cents,
        allocated_cents=allocated_cents,
        payment_name=payment_name,
    )
    return replace(partial, legs=legs)


async def post_payment(
    connection: asyncpg.Connection, *, tenant_id: UUID, plan: PaymentPlan, services: Any
) -> list[UUID]:
    """Post the plan through the accounting posting service (same transaction)."""
    service = services.optional(POSTING_SERVICE) if services is not None else None
    if service is None:
        raise errors.ValidationError(
            "Payment cannot be submitted: the accounting posting service is unavailable",
            field_errors=[
                {
                    "field": "docstatus",
                    "message": "enable the Accounting module (accounting.posting) first",
                }
            ],
        )
    posted: list[UUID] = await service.post_voucher(
        connection,
        tenant_id=tenant_id,
        voucher_type=PAYMENT_ENTRY,
        voucher_id=plan.payment_id,
        posting_date=plan.posting_date,
        services=services,
        lines=[
            {
                "account": str(leg.account),
                "debit": leg.debit,
                "credit": leg.credit,
                "transaction_currency": leg.transaction_currency,
                "transaction_amount": leg.transaction_amount,
                "exchange_rate": leg.exchange_rate,
                "party_type": leg.party_type,
                "party": leg.party,
                "remarks": leg.remarks,
            }
            for leg in plan.legs
        ],
    )
    return posted


async def reverse_payment(
    connection: asyncpg.Connection, *, tenant_id: UUID, payment_id: UUID
) -> None:
    """Append reversing ledger entries for a cancelled payment (same transaction)."""
    try:
        await reverse_entries(
            connection, tenant_id=tenant_id, source_entity=PAYMENT_ENTRY, source_id=payment_id
        )
    except (asyncpg.PostgresError, errors.ValidationError) as exc:
        # A ledger guard (accounting's write hook, or a database error)
        # refusing the reversal: the cancel names it on ``docstatus``.
        message = str(exc).split("\n")[0]
        raise errors.ValidationError(
            f"Cannot cancel {PAYMENT_ENTRY} {payment_id}: {message}",
            field_errors=[{"field": "docstatus", "message": message}],
        ) from exc
