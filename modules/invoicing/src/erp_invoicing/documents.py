"""Invoicing document helpers: kinds, stored lines and draft totals.

The engine hands controllers only the parent columns on create and
update (``erp_api.resource.write``), while the lines land in the child
table after ``before_insert`` — so the line math cannot run in
``validate``. These helpers run from the module's ``after_insert`` /
``after_update`` hooks instead: they read the stored lines in the same
transaction, resolve the base currency and exchange rate, price every
line and persist the line amounts plus the header totals. Raising rolls
the whole write back, so a refused invoice leaves no trace.

Sales and purchase invoices share one implementation; the
:class:`InvoiceKind` mapping names their tables and the account field a
line overrides. Nothing here touches another optional module's Python
package (§9.11): the currency reads are feature-gated SQL.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Final
from uuid import UUID

import asyncpg
from erp_core import errors
from erp_core.countries import document_language
from erp_core.line_amounts import NOTHING, LineAmounts, price_amounts
from erp_core.sdk import NOW, Table, update
from erp_core.tax import (
    TaxBreakdown,
    TaxContext,
    TaxLineInput,
    build_breakdown,
    calculate_for_tenant,
    text_or_none,
)

from erp_invoicing.buyer import UNIT_LIMIT, check_length
from erp_invoicing.company_copy import BANK_COLUMNS, COMPANY_COLUMNS
from erp_invoicing.currency import (
    RATE_PLACES,
    base_currency,
    currency_info,
    normalize_currency,
    quote_rate,
    valid_currency_code,
)
from erp_invoicing.kinds import INVOICE_KINDS, InvoiceKind
from erp_invoicing.money import (
    DEFAULT_PLACES,
    DEFAULT_ROUNDING,
    MAX_AMOUNT,
    to_decimal,
)
from erp_invoicing.shares import SourceShares
from erp_invoicing.tax import optional_rate, store_tax_lines

__all__ = [
    "check_posting_date",
    "load_invoice",
    "load_lines",
    "recalculate",
    "stored_rate",
    "to_date",
]

#: Write-layer tables of the invoice headers and lines, by table name.
INVOICE_WRITE_TABLES: Final = {
    table.name: table
    for kind in INVOICE_KINDS.values()
    for table in (
        Table(
            kind.parent_table,
            columns=(
                "currency_code",
                "base_currency",
                "exchange_rate",
                "subtotal",
                *(("discount_total",) if kind.discounts else ()),
                "tax_total",
                "grand_total",
                "outstanding_amount",
                "base_tax_total",
                *COMPANY_COLUMNS,
                *(BANK_COLUMNS if kind.receivable else ()),
                "status",
                "modified_at",
                "version",
            ),
        ),
        Table(
            kind.line_table,
            columns=(
                "amount",
                *(("discount_amount",) if kind.discounts else ()),
                "tax_amount",
                "applied_tax_rate",
                "reverse_charge",
                "version",
                "modified_at",
            ),
        ),
    )
}


def parent_write_table(kind: InvoiceKind) -> Table:
    """The write-layer :class:`Table` of ``kind``'s header rows."""
    return INVOICE_WRITE_TABLES[kind.parent_table]


def line_write_table(kind: InvoiceKind) -> Table:
    """The write-layer :class:`Table` of ``kind``'s line rows."""
    return INVOICE_WRITE_TABLES[kind.line_table]


def stored_rate(value: object, *, field: str = "exchange_rate") -> Decimal | None:
    """Validate a document exchange rate: positive, finite, at most six places."""
    if value is None:
        return None
    try:
        rate = to_decimal(value)
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise errors.ValidationError(
            f"Invalid exchange rate {value!r}",
            field_errors=[{"field": field, "message": "must be a decimal number"}],
        ) from exc
    if not rate.is_finite() or rate <= 0:
        raise errors.ValidationError(
            f"Invalid exchange rate {rate}",
            field_errors=[{"field": field, "message": "must be greater than zero"}],
        )
    exponent = rate.as_tuple().exponent
    if not isinstance(exponent, int) or -exponent > RATE_PLACES:
        raise errors.ValidationError(
            f"Invalid exchange rate {rate}: at most {RATE_PLACES} decimals",
            field_errors=[{"field": field, "message": f"at most {RATE_PLACES} decimals"}],
        )
    return rate


async def load_invoice(
    connection: asyncpg.Connection, *, tenant_id: UUID, kind: InvoiceKind, invoice_id: UUID
) -> dict[str, Any]:
    """Load one invoice header tenant-scoped."""
    row = await connection.fetchrow(
        f"SELECT * FROM {kind.parent_table}"
        " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
        invoice_id,
        tenant_id,
    )
    if row is None:
        raise errors.NotFound(f"Unknown {kind.entity} document {invoice_id}")
    return dict(row)


async def load_lines(
    connection: asyncpg.Connection, *, tenant_id: UUID, kind: InvoiceKind, invoice_id: UUID
) -> list[dict[str, Any]]:
    """Load the invoice's item lines in display order."""
    rows = await connection.fetch(
        f"SELECT * FROM {kind.line_table}"
        " WHERE tenant_id = $1 AND parent_id = $2 AND parent_field = 'lines'"
        " AND deleted_at IS NULL ORDER BY idx ASC, id ASC",
        tenant_id,
        invoice_id,
    )
    return [dict(row) for row in rows]


def to_date(value: object, *, field: str = "posting_date") -> date:
    """Coerce a stored date column (or its ISO text) to :class:`date`."""
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value))
    except ValueError as exc:
        raise errors.ValidationError(
            f"Invalid {field}",
            field_errors=[{"field": field, "message": "is not a valid date"}],
        ) from exc


#: A posting date outside these years is a mistyped one.
FIRST_POSTING_YEAR: Final = 1990
POSTING_YEARS_AHEAD: Final = 10


def check_posting_date(value: object) -> None:
    """Refuse a posting date that nobody can mean, such as one in the year 0026 or 9995."""
    last = datetime.now(UTC).year + POSTING_YEARS_AHEAD
    if value is None or FIRST_POSTING_YEAR <= to_date(value).year <= last:
        return
    years = {"first": str(FIRST_POSTING_YEAR), "last": str(last)}
    raise errors.ValidationError(
        "Invalid posting_date: the year is out of range",
        field_errors=[
            {
                "field": "posting_date",
                "code": "invoicing.error.posting_year",
                "message": f"the year must be from {FIRST_POSTING_YEAR} to {last}",
                **years,
            }
        ],
        code="invoicing.error.posting_year",
        params=years,
    )


def _line_error(where: str, field: str, message: str) -> errors.ValidationError:
    return errors.ValidationError(
        f"Invalid line {where}: {message}",
        field_errors=[{"field": f"{where}.{field}", "message": message}],
    )


def _price_lines(
    lines: Sequence[Mapping[str, Any]], *, places: int, rounding: str
) -> list[LineAmounts]:
    """Validate stored lines and price each within database bounds, tax excluded.

    The money checks mirror the column CHECK constraints (finite values
    below 1e16) so a hostile quantity or rate is a 400 naming the line
    instead of a database error surfacing as a 500. Tax is not computed
    here: the engine's validated breakdown owns it and its total is
    bounds-checked after the call.
    """
    priced: list[LineAmounts] = []
    for index, line in enumerate(lines):
        where = f"lines[{index}]"
        qty = to_decimal(line.get("qty"))
        rate = to_decimal(line.get("rate"))
        discount = to_decimal(line.get("discount_percent"))
        tax_rate = to_decimal(line.get("tax_rate"))
        for value, field in (
            (qty, "qty"),
            (rate, "rate"),
            (discount, "discount_percent"),
            (tax_rate, "tax_rate"),
        ):
            if not value.is_finite():
                raise _line_error(where, field, "must be a finite number")
        check_length(line.get("uom"), UNIT_LIMIT, field=f"{where}.uom")
        if qty <= 0:
            raise _line_error(where, "qty", "must be greater than zero")
        if qty >= MAX_AMOUNT:
            raise _line_error(where, "qty", "is too large")
        if rate < 0:
            raise _line_error(where, "rate", "must not be negative")
        if rate >= MAX_AMOUNT:
            raise _line_error(where, "rate", "is too large")
        if discount < 0 or discount > 100:
            raise _line_error(where, "discount_percent", "must be between 0 and 100")
        if tax_rate < 0 or tax_rate > 100:
            raise _line_error(where, "tax_rate", "must be between 0 and 100")
        if qty * rate >= MAX_AMOUNT:
            raise _line_error(where, "rate", "the line amount is too large")
        amounts = price_amounts(
            qty, rate, discount_percent=discount, places=places, rounding=rounding
        )
        if amounts.gross >= MAX_AMOUNT:  # rounded up to the bound
            raise _line_error(where, "rate", "the line amount is too large")
        priced.append(amounts)
    return priced


async def _tax_context(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    kind: InvoiceKind,
    header: Mapping[str, Any],
    places: int,
    rounding: str,
) -> TaxContext:
    """Build the provider context from the invoice and its tenant company."""
    company = await connection.fetchrow(
        "SELECT id, country FROM core.company"
        " WHERE tenant_id = $1 AND deleted_at IS NULL ORDER BY created_at, id LIMIT 1",
        tenant_id,
    )
    return TaxContext(
        tenant_id=tenant_id,
        transaction_kind="sale" if kind.receivable else "purchase",
        document_date=to_date(header.get("posting_date")),
        currency=normalize_currency(header.get("currency_code")),
        places=places,
        rounding=rounding,
        tax_country=text_or_none(header.get("tax_country"))
        or (str(company["country"]) if company and company["country"] else None),
        party_country=text_or_none(header.get("party_country")),
        party_tax_number=text_or_none(header.get("tax_number")),
        party_tax_status=text_or_none(header.get("tax_status")),
        company_id=UUID(str(company["id"])) if company is not None else None,
        language=await document_language(connection, tenant_id=tenant_id, document=header),
        connection=connection,
    )


async def _tax_breakdown(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    context: TaxContext,
    inputs: list[TaxLineInput],
    features: Any,
    services: Any,
) -> TaxBreakdown:
    """Calculate through the tenant's selected kernel provider."""
    return await calculate_for_tenant(
        connection,
        services=services,
        tenant_id=tenant_id,
        context=context,
        lines=inputs,
        features=features,
    )


async def _currency_rule(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    kind: InvoiceKind,
    currency: str,
    features: Any,
    services: Any,
) -> tuple[int, str]:
    """Decimal places and rounding of the invoice currency; unknown ones are a 400."""
    info = await currency_info(
        connection, tenant_id=tenant_id, features=features, code=currency, services=services
    )
    if info is None:
        enabled = features is not None and await features.available("masterdata.currency")
        if enabled:
            raise errors.ValidationError(
                f"Invalid {kind.entity} document: unknown currency {currency}",
                field_errors=[
                    {
                        "field": "currency_code",
                        "code": "invoicing.error.unknown_currency",
                        "message": "no active master data currency",
                    }
                ],
                code="invoicing.error.unknown_currency",
                params={"currency": currency},
            )
        return DEFAULT_PLACES, DEFAULT_ROUNDING
    return info


async def recalculate(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    kind: InvoiceKind,
    invoice_id: UUID,
    features: Any = None,
    services: Any = None,
    provided_fields: set[str] | frozenset[str] | None = None,
    stated_base: str | None = None,
    clear_old_rate: bool = False,
) -> None:
    """Recompute one draft invoice's rates, line amounts and totals.

    Runs in the document's transaction after the row and its child rows
    exist. Resolves the tenant's base currency and, for a foreign
    currency, the posting-date quote when the document carries no rate;
    then prices every line with the invoice currency's own places and
    persists the amounts plus the header totals. A line that bills an
    order or a delivery takes its share of that line
    (:mod:`erp_invoicing.shares`). At least one line is required: an
    invoice with nothing on it is never valid.

    ``stated_base`` is the base currency the row's rate was stated
    against, for a new row that does not say it: an amendment copies the
    rate, not the server-managed ``base_currency``.

    ``clear_old_rate`` is for saving a draft after the base currency
    changed: a rate against the old base is cleared, so that the right one
    can be entered. Everything else needs a rate.
    """
    header = await load_invoice(connection, tenant_id=tenant_id, kind=kind, invoice_id=invoice_id)
    lines = await load_lines(connection, tenant_id=tenant_id, kind=kind, invoice_id=invoice_id)
    if not lines:
        raise errors.ValidationError(
            f"Invalid {kind.entity} document: at least one line is required",
            field_errors=[{"field": "lines", "message": "at least one line is required"}],
        )
    effective_base = await base_currency(
        connection, tenant_id=tenant_id, services=services, features=features
    )
    stored_base = valid_currency_code(stated_base or header.get("base_currency"))
    provided = set(provided_fields or ())
    # Drafts keep the base snapshot they were created with. Only a missing
    # snapshot or a change to the tenant's effective base triggers a
    # re-base; currency and posting-date edits leave the base alone.
    rebase = stored_base is None or stored_base != effective_base
    base = effective_base if rebase else (stored_base or effective_base)
    currency = normalize_currency(header.get("currency_code"))
    places, rounding = await _currency_rule(
        connection,
        tenant_id=tenant_id,
        kind=kind,
        currency=currency,
        features=features,
        services=services,
    )
    rate = stored_rate(header.get("exchange_rate"))
    rate_explicit = "exchange_rate" in provided
    if currency == base:
        rate = Decimal(1)
    elif rebase and not rate_explicit:
        # Never keep a rate that was calculated against the previous base.
        rate = None
    # A rate the reader sees on a saved draft; the 1 of a draft in the old base
    # itself is not one they entered.
    old_rate = (
        stored_rate(header.get("exchange_rate"))
        if rate is None and stated_base is None and currency != stored_base
        else None
    )
    if rate is None:
        rate = await quote_rate(
            connection,
            tenant_id=tenant_id,
            features=features,
            from_code=currency,
            to_code=base,
            on_date=to_date(header.get("posting_date")),
            services=services,
        )
        if rate is None and old_rate is not None and not clear_old_rate:
            raise errors.ValidationError(
                f"Invalid {kind.entity} document: the exchange rate {old_rate.normalize():f} was"
                f" entered while the base currency was {stored_base}, and it is {base} now",
                field_errors=[
                    {
                        "field": "exchange_rate",
                        "code": "invoicing.error.rate_other_base",
                        "message": "entered against another base currency",
                    }
                ],
                code="invoicing.error.rate_other_base",
                params={
                    "rate": f"{old_rate.normalize():f}",
                    "stated": str(stored_base),
                    "currency": currency,
                    "base": base,
                },
            )
        if rate is None and old_rate is None:
            raise errors.ValidationError(
                f"Invalid {kind.entity} document: no exchange rate for {currency} to {base}",
                field_errors=[
                    {
                        "field": "exchange_rate",
                        "code": "invoicing.error.missing_exchange_rate",
                        "message": ("provide the rate or add a Currency Rate for the posting date"),
                    }
                ],
                code="invoicing.error.missing_exchange_rate",
                params={"currency": currency, "base": base},
            )
    priced = _price_lines(lines, places=places, rounding=rounding)
    source = await SourceShares.load(
        connection,
        tenant_id=tenant_id,
        kind=kind,
        invoice_id=invoice_id,
        lines=lines,
        currency=currency,
        places=places,
        rounding=rounding,
        features=features,
        services=services,
    )
    shares = [source.take(line) for line in lines]
    priced = [share.amounts if share else own for share, own in zip(shares, priced, strict=True)]
    context = await _tax_context(
        connection,
        tenant_id=tenant_id,
        kind=kind,
        header=header,
        places=places,
        rounding=rounding,
    )
    inputs = []
    for line, amounts in zip(lines, priced, strict=True):
        category = (
            str(line["tax_category"]).strip()
            if line.get("tax_category") not in (None, "")
            else None
        )
        line_rate = optional_rate(line.get("tax_rate"))
        # A pre-0003 line stored 0 with no category: the old default, not a
        # deliberate zero-rate override. Treat it as absent so selecting a
        # country pack recomputes it; a genuine zero override names a
        # category (and a new line always stores null when the caller omits
        # the field).
        if line_rate == 0 and category is None:
            line_rate = None
        inputs.append(
            TaxLineInput(
                net_amount=amounts.net,
                tax_rate=line_rate,
                tax_category=category,
                item=str(line.get("item")) if line.get("item") is not None else None,
            )
        )
    breakdown = await _tax_breakdown(
        connection,
        tenant_id=tenant_id,
        context=context,
        inputs=inputs,
        features=features,
        services=services,
    )
    # The provider taxes each invoice on its own; a part of an order takes its
    # share of the order's tax when the provider applied the order's rate.
    taxes = [
        replace(result, tax_amount=share.amounts.tax)
        if share is not None and share.tax_rate == result.rate
        else result
        for share, result in zip(shares, breakdown.lines, strict=True)
    ]
    breakdown = build_breakdown(breakdown.provider, taxes, context)
    line_table = line_write_table(kind)
    for line, amounts, tax in zip(lines, priced, taxes, strict=True):
        values = {
            "amount": amounts.net,
            "tax_amount": tax.tax_amount,
            "applied_tax_rate": tax.rate,
            "reverse_charge": tax.reverse_charge,
        }
        if kind.discounts:
            values["discount_amount"] = amounts.discount
        await update(connection, line_table, line["id"], values, tenant_id=tenant_id)
    total = sum(priced, NOTHING)
    grand_total = total.net + breakdown.tax_total
    for field, value in (("tax_total", breakdown.tax_total), ("grand_total", grand_total)):
        if not value.is_finite() or value >= MAX_AMOUNT:
            raise errors.ValidationError(
                f"Invalid {kind.entity} document: the {field} is too large",
                field_errors=[{"field": field, "message": "the document total is too large"}],
            )
    await store_tax_lines(
        connection,
        tenant_id=tenant_id,
        kind=kind,
        invoice_id=invoice_id,
        totals=breakdown.totals,
    )
    await update(
        connection,
        parent_write_table(kind),
        invoice_id,
        {
            "currency_code": currency,
            "base_currency": base,
            "exchange_rate": rate,
            "subtotal": total.gross,
            **({"discount_total": total.discount} if kind.discounts else {}),
            "tax_total": breakdown.tax_total,
            "grand_total": grand_total,
            "modified_at": NOW,
        },
        tenant_id=tenant_id,
    )
