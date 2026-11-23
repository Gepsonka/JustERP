"""Invoice posting: validate, build and post the ledger voucher (issue #60).

Submitting an invoice posts one balanced ``accounting.GLEntry`` voucher
through the ``accounting.posting`` registry service (plain mappings —
the module never imports ``erp_accounting``, ``ARCHITECTURE.md`` §9.11).
Cancelling appends reversals through the kernel's
:func:`erp_core.ledger.reverse_entries` (idempotent), never an update.

Sales Invoice: debit receivable, credit income and tax payable.
Purchase Invoice: debit expense (or a line's own expense account) and
tax receivable, credit payable. The party leg carries the transaction
currency, amount and rate; the counter-legs are base amounts. The base
total is distributed across accounts in smallest units, so the voucher
always balances to the cent whatever the currency's rounding does.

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

from erp_invoicing.accounts import (
    resolve_purchase_accounts,
    resolve_sales_accounts,
    validate_configured_account,
)
from erp_invoicing.currency import valid_currency_code
from erp_invoicing.documents import (
    InvoiceKind,
    kind_for,
    load_invoice,
    load_lines,
    recalculate,
    stored_rate,
    to_date,
)
from erp_invoicing.money import BASE_PLACES, MAX_AMOUNT, allocate_cents, to_decimal
from erp_invoicing.source_validation import validate_sources, validation_source

__all__ = [
    "POSTING_SERVICE",
    "PostingLeg",
    "PostingPlan",
    "post_invoice",
    "prepare_invoice",
    "reverse_invoice",
]

#: Service name the accounting module provides (``ARCHITECTURE.md`` §10.7).
POSTING_SERVICE: Final = "accounting.posting"


@dataclass(frozen=True, slots=True)
class PostingLeg:
    """One voucher leg (base amount, plus the transaction detail on the party leg)."""

    account: UUID
    debit: Decimal = Decimal(0)
    credit: Decimal = Decimal(0)
    transaction_currency: str | None = None
    transaction_amount: Decimal | None = None
    exchange_rate: Decimal | None = None
    party_type: str | None = None
    party: str | None = None


@dataclass(frozen=True, slots=True)
class PostingPlan:
    """Everything the submit path needs to post one invoice."""

    kind: InvoiceKind
    invoice_id: UUID
    invoice_name: str
    posting_date: date
    party: str
    currency: str
    base_currency: str
    exchange_rate: Decimal
    total: Decimal
    legs: tuple[PostingLeg, ...]


def _cents(amount: Decimal, *, rate: Decimal) -> int:
    """Convert a transaction amount to base-currency smallest units.

    Rounds half-up at the ledger's base scale, exactly like the posting
    service's conversion rule, so the party leg and its transaction
    detail always agree.
    """
    base = (amount * rate).quantize(Decimal(1).scaleb(-BASE_PLACES), rounding="ROUND_HALF_UP")
    return int(base * (10**BASE_PLACES))


async def _groups(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    kind: InvoiceKind,
    lines: list[dict[str, Any]],
    default_account: UUID,
) -> dict[UUID, Decimal]:
    """Sum transaction amounts per line account (override or settings default)."""
    groups: dict[UUID, Decimal] = {}
    for index, line in enumerate(lines):
        amount = to_decimal(line.get("amount"))
        if amount <= 0:
            continue
        raw = line.get(kind.line_account_field)
        if raw is None:
            account = default_account
        else:
            account = UUID(str(raw))
            await validate_configured_account(
                connection,
                tenant_id=tenant_id,
                account_id=account,
                field=f"lines[{index}].{kind.line_account_field}",
            )
        groups[account] = groups.get(account, Decimal(0)) + amount
    return groups


def _build_legs(
    *,
    kind: InvoiceKind,
    invoice_name: str,
    party: str,
    currency: str,
    base_currency: str,
    rate: Decimal,
    total: Decimal,
    tax_total: Decimal,
    groups: dict[UUID, Decimal],
    tax_account: UUID | None,
    party_account: UUID,
    receivable: bool,
) -> tuple[PostingLeg, ...]:
    """Turn the invoice totals into balanced legs (exact to the cent).

    The party leg carries the document total in base currency; income or
    expense groups share the net base by largest remainder; tax is its
    own leg. Zero-cent legs are dropped (a tiny foreign amount can round
    away), and the net must stay positive — an invoice that converts to
    nothing cannot post its party leg.
    """
    total_cents = _cents(total, rate=rate)
    tax_cents = _cents(tax_total, rate=rate) if tax_total > 0 else 0
    net_cents = total_cents - tax_cents
    if total_cents >= int(MAX_AMOUNT * (10**BASE_PLACES)):
        raise errors.ValidationError(
            f"Invalid {kind.entity} {invoice_name}: the base total is too large",
            field_errors=[{"field": "grand_total", "message": "the base amount is too large"}],
        )
    if total_cents <= 0 or net_cents <= 0:
        raise errors.ValidationError(
            f"Invalid {kind.entity} {invoice_name}: the total converts to {total_cents / 100}"
            f" {base_currency}",
            field_errors=[
                {"field": "grand_total", "message": "the base amount must be greater than zero"}
            ],
        )
    weights = [groups[account] for account in groups]
    shares = allocate_cents(weights, net_cents)
    base_total = Decimal(total_cents) / (10**BASE_PLACES)
    legs: list[PostingLeg] = [
        PostingLeg(
            account=party_account,
            debit=base_total if receivable else Decimal(0),
            credit=Decimal(0) if receivable else base_total,
            transaction_currency=None if currency == base_currency else currency,
            transaction_amount=None if currency == base_currency else total,
            exchange_rate=None if currency == base_currency else rate,
            party_type=kind.party_type,
            party=party,
        )
    ]
    for account, cents in zip(groups, shares, strict=True):
        if cents <= 0:
            continue
        base = Decimal(cents) / (10**BASE_PLACES)
        legs.append(
            PostingLeg(
                account=account,
                debit=Decimal(0) if receivable else base,
                credit=base if receivable else Decimal(0),
            )
        )
    if tax_cents > 0:
        if tax_account is None:
            raise errors.ValidationError(
                f"Invalid {kind.entity} {invoice_name}: the tax account is missing",
                field_errors=[{"field": "tax_account", "message": "choose a tax account"}],
            )
        base = Decimal(tax_cents) / (10**BASE_PLACES)
        legs.append(
            PostingLeg(
                account=tax_account,
                debit=Decimal(0) if receivable else base,
                credit=base if receivable else Decimal(0),
            )
        )
    return tuple(legs)


def _has_source_links(
    header: dict[str, Any], lines: list[dict[str, Any]], kind: InvoiceKind
) -> bool:
    """Whether this invoice names a source document (needs the provider feature)."""
    return any(
        header.get(field) is not None or any(line.get(field) for line in lines)
        for field in (*kind.header_sources, *kind.line_sources)
    )


async def _require_sources_enabled(
    header: dict[str, Any], lines: list[dict[str, Any]], kind: InvoiceKind, features: Any
) -> None:
    """Refuse source links when their optional provider is not enabled (§9.12)."""
    if not _has_source_links(header, lines, kind):
        return
    feature = "sales.pricing" if kind.receivable else "purchasing.orders"
    if features is None or not await features.available(feature):
        raise errors.ValidationError(
            f"Invalid {kind.entity} document: its source module is not enabled",
            field_errors=[
                {
                    "field": kind.header_sources[0],
                    "message": "enable the source module or clear the source links",
                }
            ],
        )


def _check_dates(header: dict[str, Any], kind: InvoiceKind) -> date:
    """Validate the stored posting/due dates and return the posting date.

    Defence in depth: the validate hook and the database CHECK already
    enforce the rule on writes; this re-checks the values the submit is
    about to post.
    """
    posting_date = to_date(header.get("posting_date"), field="posting_date")
    due_date = header.get("due_date")
    if due_date is not None and to_date(due_date, field="due_date") < posting_date:
        raise errors.ValidationError(
            f"Invalid {kind.entity} document: the due date precedes the posting date",
            field_errors=[{"field": "due_date", "message": "must be on or after the posting date"}],
        )
    return posting_date


async def _resolve_accounts(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    kind: InvoiceKind,
    header: dict[str, Any],
    currency: str,
    need_tax: bool,
) -> tuple[UUID, UUID, UUID | None]:
    """Resolve the party, line-default and (when taxed) tax accounts."""
    if kind.receivable:
        sales = await resolve_sales_accounts(
            connection, tenant_id=tenant_id, need_tax=need_tax, currency=currency
        )
        party_account, default_account, tax_account = (
            sales.receivable,
            sales.income,
            sales.tax,
        )
    else:
        purchase = await resolve_purchase_accounts(
            connection, tenant_id=tenant_id, need_tax=need_tax, currency=currency
        )
        party_account, default_account, tax_account = (
            purchase.payable,
            purchase.expense,
            purchase.tax,
        )
    if need_tax and header.get("tax_account") is not None:
        tax_account = UUID(str(header["tax_account"]))
        await validate_configured_account(
            connection,
            tenant_id=tenant_id,
            account_id=tax_account,
            field="tax_account",
        )
    if need_tax and tax_account is None:
        raise errors.ValidationError(
            f"Invalid {kind.entity} document: no tax account is configured",
            field_errors=[{"field": "tax_account", "message": "choose a tax account"}],
        )
    return party_account, default_account, tax_account


async def prepare_invoice(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    entity: str,
    invoice_id: UUID,
    features: Any,
) -> PostingPlan:
    """Validate a draft invoice and build its posting plan (submit path).

    Recomputes and persists the draft totals (so the ledger posts exactly
    what the document shows), validates the source-document links and
    over-billing, and resolves every posting account. A refusal here
    happens before anything posts. The hooks build the plan once in
    ``before_submit`` and reuse it in ``on_submit``.
    """
    kind = kind_for(entity)
    header = await load_invoice(connection, tenant_id=tenant_id, kind=kind, invoice_id=invoice_id)
    if int(header["docstatus"]) != 0:
        raise errors.ValidationError(
            f"{kind.entity} {invoice_id} is not a draft and cannot be posted",
            field_errors=[{"field": "docstatus", "message": "only drafts can be posted"}],
        )
    lines = await load_lines(connection, tenant_id=tenant_id, kind=kind, invoice_id=invoice_id)
    if not lines:
        raise errors.ValidationError(
            f"Invalid {kind.entity} document: at least one line is required",
            field_errors=[{"field": "lines", "message": "at least one line is required"}],
        )
    await _require_sources_enabled(header, lines, kind, features)
    await recalculate(
        connection, tenant_id=tenant_id, kind=kind, invoice_id=invoice_id, features=features
    )
    header = await load_invoice(connection, tenant_id=tenant_id, kind=kind, invoice_id=invoice_id)
    lines = await load_lines(connection, tenant_id=tenant_id, kind=kind, invoice_id=invoice_id)
    posting_date = _check_dates(header, kind)
    source = validation_source(kind)
    await validate_sources(
        connection,
        tenant_id=tenant_id,
        spec=source,
        invoice_id=invoice_id,
        header=header,
        lines=lines,
    )
    currency = valid_currency_code(header.get("currency_code"))
    base = valid_currency_code(header.get("base_currency"))
    if currency is None or base is None:
        raise errors.ValidationError(
            f"Invalid {kind.entity} document: the currency code is not ISO 4217",
            field_errors=[{"field": "currency_code", "message": "must be three uppercase letters"}],
        )
    rate = stored_rate(header.get("exchange_rate"))
    if rate is None:
        raise errors.ValidationError(
            f"Invalid {kind.entity} document: an exchange rate is required",
            field_errors=[{"field": "exchange_rate", "message": "must be greater than zero"}],
        )
    total = to_decimal(header.get("grand_total"))
    tax_total = to_decimal(header.get("tax_total"))
    need_tax = tax_total > 0
    party_account, default_account, tax_account = await _resolve_accounts(
        connection,
        tenant_id=tenant_id,
        kind=kind,
        header=header,
        currency=currency,
        need_tax=need_tax,
    )
    groups = await _groups(
        connection,
        tenant_id=tenant_id,
        kind=kind,
        lines=lines,
        default_account=default_account,
    )
    if not groups:
        raise errors.ValidationError(
            f"Invalid {kind.entity} document: the total is zero",
            field_errors=[{"field": "grand_total", "message": "must be greater than zero"}],
        )
    legs = _build_legs(
        kind=kind,
        invoice_name=str(header["name"]),
        party=str(header[kind.party_field]),
        currency=currency,
        base_currency=base,
        rate=rate,
        total=total,
        tax_total=tax_total,
        groups=groups,
        tax_account=tax_account,
        party_account=party_account,
        receivable=kind.receivable,
    )
    return PostingPlan(
        kind=kind,
        invoice_id=invoice_id,
        invoice_name=str(header["name"]),
        posting_date=posting_date,
        party=str(header[kind.party_field]),
        currency=currency,
        base_currency=base,
        exchange_rate=rate,
        total=total,
        legs=legs,
    )


async def post_invoice(
    connection: asyncpg.Connection, *, tenant_id: UUID, plan: PostingPlan, services: Any
) -> list[UUID]:
    """Post the plan through the accounting posting service (same transaction)."""
    service = services.optional(POSTING_SERVICE) if services is not None else None
    if service is None:
        raise errors.ValidationError(
            "Invoice cannot be submitted: the accounting posting service is unavailable",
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
        voucher_type=plan.kind.entity,
        voucher_id=plan.invoice_id,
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
                "remarks": plan.invoice_name,
            }
            for leg in plan.legs
        ],
    )
    return posted


async def reverse_invoice(
    connection: asyncpg.Connection, *, tenant_id: UUID, entity: str, invoice_id: UUID
) -> None:
    """Append reversing ledger entries for a cancelled invoice (same transaction)."""
    try:
        await reverse_entries(
            connection, tenant_id=tenant_id, source_entity=entity, source_id=invoice_id
        )
    except asyncpg.PostgresError as exc:
        message = str(exc).split("\n")[0]
        raise errors.ValidationError(
            f"Cannot cancel {entity} {invoice_id}: {message}",
            field_errors=[{"field": "docstatus", "message": message}],
        ) from exc
