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

An invoice may be worth zero when it bills an order, a delivery or a
receipt at that document's own price: a free item, or the last piece of a
line whose parts already add up to its amount (issue #456). It writes no
ledger entries and is paid at once.

All functions take the request transaction's connection and never
commit: a refusal rolls the whole submit/cancel back.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

import asyncpg
from erp_core import errors
from erp_core.ledger import reverse_entries
from erp_core.sdk import update, update_where
from erp_core.services import ServiceRegistry
from erp_core.tax import (
    TaxProvider,
    configured_provider_code,
    resolve_accounts,
    resolve_provider,
)

from erp_invoicing.accounts import (
    accounts_service,
    check_account,
    resolve_purchase_accounts,
    resolve_sales_accounts,
    resolve_tax_account,
    settings_accounts,
)
from erp_invoicing.company_copy import company_copy
from erp_invoicing.currency import valid_currency_code
from erp_invoicing.documents import (
    check_posting_date,
    load_invoice,
    load_lines,
    parent_write_table,
    recalculate,
    stored_rate,
    to_date,
)
from erp_invoicing.kinds import InvoiceKind, kind_for
from erp_invoicing.ledger_currency import book_base_currency
from erp_invoicing.money import BASE_PLACES, MAX_AMOUNT, allocate_cents, to_decimal
from erp_invoicing.source_validation import validate_sources, validation_source
from erp_invoicing.tax import TaxRow, load_tax_lines, tax_write_table

__all__ = [
    "POSTING_SERVICE",
    "BaseTax",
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
class BaseTax:
    """The tax in smallest units of the base currency, as the ledger gets it."""

    charged: int
    #: Share of each stored tax row that posts something, reverse charge included.
    rows: Mapping[UUID, int]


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
    base_tax: BaseTax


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
    services: Any = None,
) -> dict[UUID, Decimal]:
    """Sum transaction amounts per line account (override or settings default).

    Every line override is validated from one ``accounting.accounts`` call.
    """
    overrides = {
        index: UUID(str(line[kind.line_account_field]))
        for index, line in enumerate(lines)
        if to_decimal(line.get("amount")) > 0 and line.get(kind.line_account_field) is not None
    }
    known = (
        await accounts_service(services).accounts(
            connection, tenant_id=tenant_id, ids=overrides.values()
        )
        if overrides
        else {}
    )
    groups: dict[UUID, Decimal] = {}
    for index, line in enumerate(lines):
        amount = to_decimal(line.get("amount"))
        if amount <= 0:
            continue
        account = overrides.get(index, default_account)
        if index in overrides:
            check_account(known.get(account), field=f"lines[{index}].{kind.line_account_field}")
        groups[account] = groups.get(account, Decimal(0)) + amount
    return groups


@dataclass(frozen=True, slots=True)
class TaxPostingLine:
    """One stored tax row as a ledger leg (base amounts stay in cents)."""

    row: UUID
    account: UUID
    amount: Decimal
    self_assessed: bool = False
    counter_account: UUID | None = None


def _counter_legs(
    accounts: Sequence[UUID], cents: Sequence[int], *, receivable: bool
) -> list[PostingLeg]:
    """The legs opposite the party's, one per account that gets any money."""
    return [
        PostingLeg(
            account=account,
            debit=Decimal(0) if receivable else Decimal(share) / (10**BASE_PLACES),
            credit=Decimal(share) / (10**BASE_PLACES) if receivable else Decimal(0),
        )
        for account, share in zip(accounts, cents, strict=True)
        if share > 0
    ]


def _base_tax(tax_lines: Sequence[TaxPostingLine], *, tax_total: Decimal, rate: Decimal) -> BaseTax:
    """Convert the tax once and share it out, so rows and ledger never differ by a cent.

    The tax the party pays and the reverse charge are converted apart: only the
    first is part of the invoice total.
    """
    charged = [line for line in tax_lines if not line.self_assessed and line.amount > 0]
    self_assessed = [line for line in tax_lines if line.self_assessed and line.amount > 0]
    charged_cents = _cents(tax_total, rate=rate) if tax_total > 0 else 0
    self_cents = _cents(sum((line.amount for line in self_assessed), Decimal(0)), rate=rate)
    rows: dict[UUID, int] = {}
    for lines, cents in ((charged, charged_cents), (self_assessed, self_cents)):
        shares = allocate_cents([line.amount for line in lines], cents)
        rows |= {line.row: share for line, share in zip(lines, shares, strict=True)}
    return BaseTax(charged=charged_cents, rows=rows)


def _build_legs(
    *,
    kind: InvoiceKind,
    invoice_name: str,
    party: str,
    currency: str,
    base_currency: str,
    rate: Decimal,
    total: Decimal,
    base_tax: BaseTax,
    groups: dict[UUID, Decimal],
    tax_lines: tuple[TaxPostingLine, ...],
    party_account: UUID,
    receivable: bool,
) -> tuple[PostingLeg, ...]:
    """Turn the invoice totals and stored tax rows into balanced legs.

    The party leg carries the document total in base currency; income or
    expense groups share the net base by largest remainder. Charged tax
    rows share the tax pool in smallest units, so the legs still add up
    exactly when several rates or a foreign currency round differently.
    Reverse-charge purchase rows add both sides (input debit, output
    credit) without changing the document total. Zero-cent legs are
    dropped, so an invoice worth zero has none. An invoice that is worth
    something but converts to nothing is refused: the ledger could not show
    what the party owes.
    """
    total_cents = _cents(total, rate=rate)
    net_cents = total_cents - base_tax.charged
    if total_cents >= int(MAX_AMOUNT * (10**BASE_PLACES)):
        raise errors.ValidationError(
            f"Invalid {kind.entity} {invoice_name}: the base total is too large",
            field_errors=[{"field": "grand_total", "message": "the base amount is too large"}],
        )
    if total > 0 and total_cents <= 0:
        raise errors.ValidationError(
            f"Invalid {kind.entity} {invoice_name}: the total converts to {total_cents / 100}"
            f" {base_currency}",
            field_errors=[
                {
                    "field": "grand_total",
                    "code": "invoicing.error.below_base_unit",
                    "message": "the base amount must be greater than zero",
                }
            ],
            code="invoicing.error.below_base_unit",
            params={"currency": base_currency},
        )
    weights = [groups[account] for account in groups]
    shares = allocate_cents(weights, net_cents)
    base_total = Decimal(total_cents) / (10**BASE_PLACES)
    legs: list[PostingLeg] = []
    if total_cents > 0:
        legs.append(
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
        )
    legs.extend(_counter_legs(list(groups), shares, receivable=receivable))
    charged = [line for line in tax_lines if not line.self_assessed and line.amount > 0]
    legs.extend(
        _counter_legs(
            [line.account for line in charged],
            [base_tax.rows[line.row] for line in charged],
            receivable=receivable,
        )
    )
    for line in (line for line in tax_lines if line.self_assessed and line.amount > 0):
        cents = base_tax.rows[line.row]
        if cents <= 0:
            continue
        if line.counter_account is None:
            raise errors.ValidationError(
                f"Invalid {kind.entity} {invoice_name}: the reverse-charge tax account is missing",
                field_errors=[
                    {"field": "tax_account", "message": "choose a reverse-charge tax account"}
                ],
            )
        base = Decimal(cents) / (10**BASE_PLACES)
        legs.append(PostingLeg(account=line.account, debit=base, credit=Decimal(0)))
        legs.append(PostingLeg(account=line.counter_account, debit=Decimal(0), credit=base))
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
    feature = validation_source(kind).feature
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
    check_posting_date(posting_date)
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
    currency: str,
    services: Any = None,
) -> tuple[UUID, UUID]:
    """Resolve the party and line-default accounts (tax accounts separately)."""
    if kind.receivable:
        sales = await resolve_sales_accounts(
            connection, tenant_id=tenant_id, need_tax=False, currency=currency, services=services
        )
        return sales.receivable, sales.income
    purchase = await resolve_purchase_accounts(
        connection, tenant_id=tenant_id, need_tax=False, currency=currency, services=services
    )
    return purchase.payable, purchase.expense


async def _resolve_tax_accounts(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    kind: InvoiceKind,
    header: dict[str, Any],
    provider: TaxProvider,
    rows: list[TaxRow],
    services: Any = None,
) -> tuple[UUID | None, UUID | None]:
    """Resolve the output/input VAT accounts a stored breakdown needs."""
    settings = await settings_accounts(connection, tenant_id=tenant_id)
    pack = await resolve_accounts(provider, connection, tenant_id=tenant_id)
    header_override = (
        UUID(str(header["tax_account"])) if header.get("tax_account") is not None else None
    )
    if kind.receivable:
        output_configured = header_override or pack.output or settings["tax_payable_account"]
        input_configured = pack.input or settings["tax_receivable_account"]
    else:
        output_configured = pack.output or settings["tax_payable_account"]
        input_configured = header_override or pack.input or settings["tax_receivable_account"]
    nonzero = [row for row in rows if to_decimal(row.get("tax_amount")) != 0]
    if kind.receivable:
        need_output = any(not bool(row["reverse_charge"]) for row in nonzero)
        need_input = False
    else:
        need_output = any(bool(row["reverse_charge"]) for row in nonzero)
        need_input = bool(nonzero)
    output_account = (
        await resolve_tax_account(
            connection,
            tenant_id=tenant_id,
            role="output",
            configured=output_configured,
            field="tax_account" if kind.receivable and header_override else "output_tax_account",
            services=services,
        )
        if need_output
        else None
    )
    input_account = (
        await resolve_tax_account(
            connection,
            tenant_id=tenant_id,
            role="input",
            configured=input_configured,
            field="tax_account" if not kind.receivable and header_override else "input_tax_account",
            services=services,
        )
        if need_input
        else None
    )
    if need_output and output_account is None:
        raise errors.ValidationError(
            f"Invalid {kind.entity} document: no output tax account is configured",
            field_errors=[{"field": "tax_account", "message": "choose an output VAT account"}],
        )
    if need_input and input_account is None:
        raise errors.ValidationError(
            f"Invalid {kind.entity} document: no input tax account is configured",
            field_errors=[{"field": "tax_account", "message": "choose an input VAT account"}],
        )
    return output_account, input_account


def _tax_posting_entries(
    rows: list[TaxRow],
    *,
    kind: InvoiceKind,
    output_account: UUID | None,
    input_account: UUID | None,
) -> tuple[TaxPostingLine, ...]:
    """Turn resolved stored tax rows into ledger entries (pure)."""
    primary: UUID | None = output_account if kind.receivable else input_account
    entries: list[TaxPostingLine] = []
    for row in rows:
        amount = to_decimal(row.get("tax_amount"))
        reverse = bool(row["reverse_charge"])
        if amount == 0 or primary is None:
            continue
        if kind.receivable and reverse:
            continue
        entries.append(
            TaxPostingLine(
                row=UUID(str(row["id"])),
                account=primary,
                amount=amount,
                self_assessed=bool(reverse and not kind.receivable),
                counter_account=output_account if reverse and not kind.receivable else None,
            )
        )
    return tuple(entries)


async def _store_tax_accounts(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    kind: InvoiceKind,
    invoice_id: UUID,
    account: UUID | None,
) -> None:
    """Persist the primary tax account on every stored tax row (one UPDATE)."""
    if account is None:
        return
    await update_where(
        connection,
        tax_write_table(kind),
        {"tax_account": account},
        {"parent_id": invoice_id, "parent_field": "tax_breakdown"},
        tenant_id=tenant_id,
    )


async def _prepare_tax_entries(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    kind: InvoiceKind,
    header: dict[str, Any],
    provider: TaxProvider,
    services: Any = None,
) -> tuple[TaxPostingLine, ...]:
    """Load rows, resolve accounts, persist them and build the entries."""
    rows = await load_tax_lines(
        connection, tenant_id=tenant_id, kind=kind, invoice_id=UUID(str(header["id"]))
    )
    output_account, input_account = await _resolve_tax_accounts(
        connection,
        tenant_id=tenant_id,
        kind=kind,
        header=header,
        provider=provider,
        rows=rows,
        services=services,
    )
    await _store_tax_accounts(
        connection,
        tenant_id=tenant_id,
        kind=kind,
        invoice_id=UUID(str(header["id"])),
        account=output_account if kind.receivable else input_account,
    )
    return _tax_posting_entries(
        rows, kind=kind, output_account=output_account, input_account=input_account
    )


async def _build_posting_plan(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    kind: InvoiceKind,
    header: dict[str, Any],
    lines: list[dict[str, Any]],
    services: ServiceRegistry | None,
    features: Any = None,
    zero_allowed: bool = False,
) -> PostingPlan:
    """Resolve accounts and build the balanced legs for one validated draft.

    ``zero_allowed`` is for an invoice that bills its sources at their own
    price: a free item, or the last piece of a line worth less than a cent.
    Any other total of zero is a price somebody forgot.
    """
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
            field_errors=[
                {
                    "field": "exchange_rate",
                    "code": "invoicing.error.invalid_exchange_rate",
                    "message": "must be greater than zero",
                }
            ],
            code="invoicing.error.invalid_exchange_rate",
        )
    total = to_decimal(header.get("grand_total"))
    tax_total = to_decimal(header.get("tax_total"))
    party_account, default_account = await _resolve_accounts(
        connection,
        tenant_id=tenant_id,
        kind=kind,
        currency=currency,
        services=services,
    )
    provider_code = await configured_provider_code(
        connection, tenant_id=tenant_id, services=services, features=features
    )
    provider = resolve_provider(services, provider_code)
    tax_lines = await _prepare_tax_entries(
        connection,
        tenant_id=tenant_id,
        kind=kind,
        header=header,
        provider=provider,
        services=services,
    )
    groups = await _groups(
        connection,
        tenant_id=tenant_id,
        kind=kind,
        lines=lines,
        default_account=default_account,
        services=services,
    )
    if total == 0 and not zero_allowed:
        raise errors.ValidationError(
            f"Invalid {kind.entity} document: the total is zero",
            field_errors=[
                {
                    "field": "grand_total",
                    "code": "invoicing.error.total_not_positive",
                    "message": "must be greater than zero, unless every line bills an order or"
                    " a delivery at its price",
                }
            ],
            code="invoicing.error.total_not_positive",
        )
    base_tax = _base_tax(tax_lines, tax_total=tax_total, rate=rate)
    legs = _build_legs(
        kind=kind,
        invoice_name=str(header["name"]),
        party=str(header[kind.party_field]),
        currency=currency,
        base_currency=base,
        rate=rate,
        total=total,
        base_tax=base_tax,
        groups=groups,
        tax_lines=tax_lines,
        party_account=party_account,
        receivable=kind.receivable,
    )
    return PostingPlan(
        kind=kind,
        invoice_id=UUID(str(header["id"])),
        invoice_name=str(header["name"]),
        posting_date=to_date(header.get("posting_date")),
        party=str(header[kind.party_field]),
        currency=currency,
        base_currency=base,
        exchange_rate=rate,
        total=total,
        legs=legs,
        base_tax=base_tax,
    )


async def _store_final_details(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    plan: PostingPlan,
    features: Any,
    services: ServiceRegistry | None,
) -> None:
    """Write what the invoice keeps from now on: our details and the tax in base currency.

    The base amounts only on an invoice in another currency; otherwise they
    would repeat the tax.
    """
    foreign = plan.currency != plan.base_currency
    unit = Decimal(1).scaleb(-BASE_PLACES)
    await update(
        connection,
        parent_write_table(plan.kind),
        plan.invoice_id,
        {
            **await company_copy(
                connection,
                tenant_id=tenant_id,
                kind=plan.kind,
                currency=plan.currency,
                features=features,
                services=services,
            ),
            "base_tax_total": plan.base_tax.charged * unit if foreign else None,
        },
        tenant_id=tenant_id,
    )
    if foreign:
        for row, cents in plan.base_tax.rows.items():
            await update(
                connection,
                tax_write_table(plan.kind),
                row,
                {"base_tax_amount": cents * unit},
                tenant_id=tenant_id,
            )


async def prepare_invoice(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    entity: str,
    invoice_id: UUID,
    features: Any,
    services: ServiceRegistry | None = None,
) -> PostingPlan:
    """Validate a draft invoice and build its posting plan (submit path).

    Recomputes and persists the draft totals (so the ledger posts exactly
    what the document shows), validates the source-document links and
    over-billing, and resolves every posting account. A refusal here
    happens before anything posts. The hooks build the plan once in
    ``before_submit`` and reuse it in ``on_submit``.
    """
    kind = kind_for(entity)
    # Held to the end of the posting: the totals below read it.
    await book_base_currency(connection, tenant_id=tenant_id, services=services, features=features)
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
        connection,
        tenant_id=tenant_id,
        kind=kind,
        invoice_id=invoice_id,
        features=features,
        services=services,
    )
    header = await load_invoice(connection, tenant_id=tenant_id, kind=kind, invoice_id=invoice_id)
    lines = await load_lines(connection, tenant_id=tenant_id, kind=kind, invoice_id=invoice_id)
    _check_dates(header, kind)
    source = validation_source(kind)
    on_source_terms = await validate_sources(
        connection,
        tenant_id=tenant_id,
        spec=source,
        invoice_id=invoice_id,
        header=header,
        lines=lines,
        services=services,
    )
    plan = await _build_posting_plan(
        connection,
        tenant_id=tenant_id,
        kind=kind,
        header=header,
        lines=lines,
        services=services,
        features=features,
        zero_allowed=on_source_terms,
    )
    await _store_final_details(
        connection, tenant_id=tenant_id, plan=plan, features=features, services=services
    )
    return plan


def _posting_service(services: Any, *, action: str) -> Any:
    service = services.optional(POSTING_SERVICE) if services is not None else None
    if service is None:
        raise errors.ValidationError(
            f"Invoice cannot be {action}: the accounting posting service is unavailable",
            field_errors=[
                {
                    "field": "docstatus",
                    "message": "enable the Accounting module (accounting.posting) first",
                }
            ],
        )
    return service


async def post_invoice(
    connection: asyncpg.Connection, *, tenant_id: UUID, plan: PostingPlan, services: Any
) -> list[UUID]:
    """Post the plan through the accounting posting service (same transaction).

    An invoice worth zero writes no entries, but its date must be open too.
    """
    service = _posting_service(services, action="submitted")
    if not plan.legs:
        await service.check_posting_date(
            connection, tenant_id=tenant_id, posting_date=plan.posting_date
        )
        return []
    posted: list[UUID] = await service.post_voucher(
        connection,
        tenant_id=tenant_id,
        voucher_type=plan.kind.entity,
        voucher_id=plan.invoice_id,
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
                "remarks": plan.invoice_name,
            }
            for leg in plan.legs
        ],
    )
    return posted


async def reverse_invoice(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    entity: str,
    invoice_id: UUID,
    total: Decimal,
    posting_date: date,
    services: Any,
) -> None:
    """Append reversing ledger entries for a cancelled invoice (same transaction).

    An invoice worth zero may have posted nothing. Then there is nothing to
    reverse, but its date must be open, as for every other invoice.
    """
    try:
        try:
            await reverse_entries(
                connection, tenant_id=tenant_id, source_entity=entity, source_id=invoice_id
            )
        except errors.NotFound:
            if total != 0:
                raise
            await _posting_service(services, action="cancelled").check_posting_date(
                connection, tenant_id=tenant_id, posting_date=posting_date
            )
    except (asyncpg.PostgresError, errors.ValidationError) as exc:
        # A ledger guard (accounting's write hook, or a database error)
        # refusing the reversal: the cancel names it on ``docstatus``.
        message = str(exc).split("\n")[0]
        raise errors.ValidationError(
            f"Cannot cancel {entity} {invoice_id}: {message}",
            field_errors=[{"field": "docstatus", "message": message}],
        ) from exc
