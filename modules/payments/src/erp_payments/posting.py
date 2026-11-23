"""Payment posting: validate, build and post the ledger voucher (issue #61).

Submitting a payment posts one balanced ``accounting.GLEntry`` voucher
through the ``accounting.posting`` registry service (plain mappings —
this module never imports ``erp_accounting``, ``ARCHITECTURE.md`` §9.11)
and moves each allocated invoice's outstanding amount through the
``invoicing.invoices`` service. Cancelling appends reversals and restores
the outstanding amounts in the same transaction.

Receive: debit the bank/cash account, credit each invoice's receivable
(party leg), and credit the configured advance account for any remainder.
Pay: debit each payable (party leg) and the advance account for any
remainder, then credit the bank/cash account. Party legs carry the
transaction currency, amount and rate; counter-legs are base amounts.
The base total is distributed across allocation legs in smallest units,
so the voucher always balances to the cent.

All functions take the request transaction's connection and never
commit: a refusal rolls the whole submit/cancel back.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

import asyncpg
from erp_core import errors
from erp_core.ledger import reverse_entries

from erp_payments.currency import (
    DEFAULT_CURRENCY,
    quote_rate,
    stored_rate,
    valid_currency_code,
)
from erp_payments.documents import (
    ADVANCE_ACCOUNT,
    INVOICE_ENTITIES,
    PAY,
    PAYMENT_ENTRY,
    RECEIVE,
    allocation_rows,
    load_allocations,
    load_payment,
    load_settings,
    to_date,
    validate_account,
)
from erp_payments.money import BASE_PLACES, MAX_AMOUNT, allocate_cents, to_decimal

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
INVOICE_SERVICE: Final = "invoicing.invoices"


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


def _cents(amount: Decimal, *, rate: Decimal) -> int:
    """Convert a transaction amount to base-currency smallest units."""
    base = (amount * rate).quantize(Decimal(1).scaleb(-BASE_PLACES), rounding="ROUND_HALF_UP")
    return int(base * (10**BASE_PLACES))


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
    invoice_service = services.optional(INVOICE_SERVICE) if services is not None else None
    if invoice_service is None:
        raise errors.ValidationError(
            "Payment cannot be submitted: the invoicing service is unavailable",
            field_errors=[{"field": "docstatus", "message": "enable the Invoicing module first"}],
        )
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
            field_errors=[{"field": "amount", "message": "must be greater than zero"}],
        )
    currency = valid_currency_code(header["currency_code"])
    if currency is None:
        raise errors.ValidationError(
            f"Invalid {PAYMENT_ENTRY} document: the currency code is not ISO 4217",
            field_errors=[{"field": "currency_code", "message": "must be three uppercase letters"}],
        )
    base = valid_currency_code(await invoice_service.base_currency(connection, tenant_id=tenant_id))
    if base is None:
        base = DEFAULT_CURRENCY
    posting_date = to_date(header["posting_date"])
    rate = stored_rate(header.get("exchange_rate"))
    if currency == base:
        rate = Decimal(1)
    elif rate is None:
        rate = await quote_rate(
            connection,
            tenant_id=tenant_id,
            features=features,
            from_code=currency,
            to_code=base,
            on_date=posting_date,
        )
        if rate is None:
            raise errors.ValidationError(
                f"Invalid {PAYMENT_ENTRY} document: no exchange rate for {currency} to {base}",
                field_errors=[
                    {
                        "field": "exchange_rate",
                        "message": "provide the rate or add a Currency Rate for the posting date",
                    }
                ],
            )
    payment_account = UUID(str(header["payment_account"]))
    await validate_account(
        connection,
        tenant_id=tenant_id,
        account_id=payment_account,
        field="payment_account",
        currency=currency,
    )
    bank_account = header.get("bank_account")
    if bank_account is not None:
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
    rows = allocation_rows(
        await load_allocations(connection, tenant_id=tenant_id, payment_id=payment_id)
    )
    labels = {item.invoice_type for item in rows}
    ids = [item.invoice_id for item in rows]
    if len(ids) != len(set(ids)):
        raise errors.ValidationError(
            "Invalid payment: an invoice is allocated twice",
            field_errors=[{"field": "allocations", "message": "each invoice may appear once"}],
        )
    if sum((item.amount for item in rows), Decimal(0)) > amount:
        raise errors.ValidationError(
            "Invalid payment: allocations exceed the payment amount",
            field_errors=[
                {"field": "allocations", "message": "allocated more than the payment amount"}
            ],
        )
    expected_label = "Sales Invoice" if payment_type == RECEIVE else "Purchase Invoice"
    if any(label != expected_label for label in labels):
        raise errors.ValidationError(
            f"Invalid payment: a {payment_type} payment allocates {expected_label}s",
            field_errors=[{"field": "allocations", "message": f"choose {expected_label} rows"}],
        )
    locked = await invoice_service.lock_invoices(
        connection,
        tenant_id=tenant_id,
        invoices=[(INVOICE_ENTITIES[item.invoice_type], item.invoice_id) for item in rows],
    )
    payment_party = party.casefold()
    allocations: list[AllocationPlan] = []
    for index, item in enumerate(rows):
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
                        "message": "allocated more than the invoice outstanding amount",
                    }
                ],
            )
        account = await invoice_service.party_account(
            connection, tenant_id=tenant_id, entity=entity, invoice_id=item.invoice_id
        )
        allocations.append(
            AllocationPlan(
                invoice_entity=entity,
                invoice_id=item.invoice_id,
                invoice_name=str(invoice["name"]),
                amount=item.amount,
                account=account,
            )
        )
    advance = (await load_settings(connection, tenant_id=tenant_id))[ADVANCE_ACCOUNT]
    unallocated = sum((item.amount for item in allocations), Decimal(0))
    unallocated = amount - unallocated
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
        )
    total_cents = _cents(amount, rate=rate)
    allocated_total = sum((item.amount for item in allocations), Decimal(0))
    allocated_cents = _cents(allocated_total, rate=rate) if allocations else 0
    remainder_cents = total_cents - allocated_cents
    receivable = payment_type == RECEIVE
    party_type = "Customer" if receivable else "Supplier"
    shares = (
        allocate_cents([item.amount for item in allocations], allocated_cents)
        if allocations
        else []
    )
    legs: list[PostingLeg] = []
    for alloc, cents in zip(allocations, shares, strict=True):
        if cents <= 0:
            continue
        base_amount = Decimal(cents) / (10**BASE_PLACES)
        legs.append(
            PostingLeg(
                account=alloc.account,
                debit=Decimal(0) if receivable else base_amount,
                credit=base_amount if receivable else Decimal(0),
                transaction_currency=None if currency == base else currency,
                transaction_amount=None if currency == base else alloc.amount,
                exchange_rate=None if currency == base else rate,
                party_type=party_type,
                party=party,
                remarks=alloc.invoice_name,
            )
        )
    if remainder_cents > 0:
        base_amount = Decimal(remainder_cents) / (10**BASE_PLACES)
        if advance is None:  # pragma: no cover - guarded above
            raise errors.IntegrationError("advance account vanished after validation")
        legs.append(
            PostingLeg(
                account=advance,
                debit=base_amount if not receivable else Decimal(0),
                credit=base_amount if receivable else Decimal(0),
                remarks=payment_name(header, payment_id),
            )
        )
    total_base = Decimal(total_cents) / (10**BASE_PLACES)
    if receivable:
        legs.append(
            PostingLeg(
                account=payment_account,
                debit=total_base,
                credit=Decimal(0),
                remarks=payment_name(header, payment_id),
            )
        )
    else:
        legs.append(
            PostingLeg(
                account=payment_account,
                debit=Decimal(0),
                credit=total_base,
                remarks=payment_name(header, payment_id),
            )
        )
    debit = sum((leg.debit for leg in legs), Decimal(0))
    credit = sum((leg.credit for leg in legs), Decimal(0))
    if debit != credit:
        raise errors.IntegrationError(
            f"payment {payment_id} built an unbalanced voucher ({debit} vs {credit})"
        )
    return PaymentPlan(
        payment_id=payment_id,
        payment_name=payment_name(header, payment_id),
        payment_type=payment_type,
        posting_date=posting_date,
        party=party,
        currency=currency,
        base_currency=base,
        exchange_rate=rate,
        amount=amount,
        unallocated_amount=unallocated,
        allocations=tuple(allocations),
        legs=tuple(legs),
    )


def payment_name(header: dict[str, Any], payment_id: UUID) -> str:
    """The payment's display name (falls back to its id for malformed rows)."""
    value = header.get("name")
    return str(value) if value is not None else str(payment_id)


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
    except asyncpg.PostgresError as exc:
        message = str(exc).split("\n")[0]
        raise errors.ValidationError(
            f"Cannot cancel {PAYMENT_ENTRY} {payment_id}: {message}",
            field_errors=[{"field": "docstatus", "message": message}],
        ) from exc
