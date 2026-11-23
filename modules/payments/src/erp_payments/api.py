"""Payments module API routes (issue #61).

``router`` holds the module's custom endpoints; the API mounts it under
``/api/v1/m/payments`` plus the stable ``api_prefix``
(``/api/v1/payments``) with router-level auth, tenant, rate-limit and
enablement guards, so the routes below only declare their own grants
(``ARCHITECTURE.md`` §9.11, §10.6).

- payment from an invoice: create one draft and submit it, allocating
  the invoice remainder (and posting any excess as an advance);
- CSV statement import, idempotent by file hash;
- reconciliation read, match/un-match and create-payment-from-line.

All writes go through the generic write path (``create_document``) so
grants, validation, audit and events behave exactly like the API.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Annotated, Any
from uuid import UUID

from erp_api.registries import EngineRegistries, get_engine_registries
from erp_api.resource.compiled import EngineHandle
from erp_api.resource.lifecycle import submit_document
from erp_api.resource.read import read_document
from erp_api.resource.write import create_document
from erp_core import errors
from erp_core.deps import CurrentContext, RequestContext, TransactionContext
from erp_core.permissions import require_permission
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field

from erp_payments import matching
from erp_payments.documents import (
    BANK_ACCOUNT,
    BANK_STATEMENT,
    BANK_STATEMENT_LINE,
    INVOICE_ENTITIES,
    INVOICE_LABELS,
    PAY,
    PAYMENT_ENTRY,
    RECEIVE,
    SALES_INVOICE,
)
from erp_payments.imports import import_statement
from erp_payments.money import DEFAULT_PLACES, round_money, to_decimal
from erp_payments.posting import INVOICE_SERVICE, POSTING_SERVICE

__all__ = ["router"]

RegistriesContext = Annotated[EngineRegistries, Depends(get_engine_registries)]
PaymentCreate = Annotated[CurrentContext, Depends(require_permission(PAYMENT_ENTRY, "create"))]
StatementWrite = Annotated[CurrentContext, Depends(require_permission(BANK_STATEMENT, "write"))]
StatementLineCreate = Annotated[
    CurrentContext, Depends(require_permission(BANK_STATEMENT_LINE, "create"))
]
StatementLineWrite = Annotated[
    CurrentContext, Depends(require_permission(BANK_STATEMENT_LINE, "write"))
]
StatementLineRead = Annotated[
    CurrentContext, Depends(require_permission(BANK_STATEMENT_LINE, "read"))
]
PaymentRead = Annotated[CurrentContext, Depends(require_permission(PAYMENT_ENTRY, "read"))]

#: Module router with paths relative to the mount point (``ARCHITECTURE.md`` §10.6).
router = APIRouter()


def _engine(
    ctx: RequestContext, tx: TransactionContext, registries: EngineRegistries
) -> EngineHandle:
    """Engine handle for module routes (same shape as the generic routes)."""
    return EngineHandle(
        tx=tx,
        registries=registries,
        tenant_id=UUID(ctx.tenant_id),
        user_id=UUID(ctx.user_id),
        roles=tuple(ctx.roles),
    )


class RegisterPaymentRequest(BaseModel):
    """Record one payment against a submitted invoice.

    The allocation is the smaller of ``amount`` and the invoice's
    outstanding amount; any excess becomes an advance on the payment.
    """

    model_config = ConfigDict(extra="forbid")

    amount: Decimal = Field(gt=0, description="Payment amount in the invoice currency")
    posting_date: date = Field(description="Payment posting date")
    payment_account: UUID = Field(description="Bank or cash chart account")
    bank_account: UUID | None = Field(
        default=None, description="Optional bank master for later statement matching"
    )
    reference: str | None = Field(default=None, description="Cheque/transfer reference")
    exchange_rate: Decimal | None = Field(
        default=None, gt=0, description="Invoice-currency to base rate (optional override)"
    )


class MatchRequest(BaseModel):
    """Match one statement line to a submitted payment."""

    model_config = ConfigDict(extra="forbid")

    payment_entry: UUID = Field(description="Submitted Payment Entry id")


class CreatePaymentFromLineRequest(BaseModel):
    """Create, submit and match a payment from one statement line."""

    model_config = ConfigDict(extra="forbid")

    party: str | None = Field(default=None, description="Customer or supplier name")


class StatementImportRequest(BaseModel):
    """Import a mapped CSV statement batch."""

    model_config = ConfigDict(extra="forbid")

    bank_account: UUID = Field(description="Bank account master")
    statement_date: date = Field(description="Statement date")
    opening_balance: Decimal | None = Field(default=None, description="Optional opening balance")
    closing_balance: Decimal = Field(default=Decimal(0), description="Bank closing balance")
    currency_code: str | None = Field(default=None, description="Must match the bank account")
    csv_text: str = Field(description="CSV file content")
    mapping: dict[str, str] = Field(
        description="Canonical date/description/amount/reference -> CSV header names"
    )
    delimiter: str = Field(default=",", min_length=1, max_length=1)
    date_format: str = Field(default="%Y-%m-%d", description="strptime format for the date column")
    decimal_separator: str = Field(default=".", min_length=1, max_length=1)
    thousands_separator: str = Field(default=",", min_length=1, max_length=1)
    source_file_name: str | None = Field(default=None, description="Original file name")
    period_start: date | None = Field(default=None, description="Statement period start")
    period_end: date | None = Field(default=None, description="Statement period end")


class ImportResponse(BaseModel):
    """Result of a statement import."""

    model_config = ConfigDict(extra="ignore")

    statement: dict[str, Any]
    created: bool
    line_count: int


@router.post(
    "/invoices/{invoice_entity}/{invoice_id}/register-payment",
    summary="Record and submit a payment against an invoice",
    operation_id="payments_register_invoice_payment",
    responses={
        400: {"description": "Invoice not submitted, over-allocation, missing account or currency"},
        403: {"description": "No payment create/submit grant or no invoice read grant"},
        404: {"description": "Unknown invoice in this tenant"},
    },
)
async def register_payment(
    invoice_entity: str,
    invoice_id: UUID,
    body: RegisterPaymentRequest,
    ctx: PaymentCreate,
    tx: TransactionContext,
    registries: RegistriesContext,
) -> dict[str, Any]:
    """Create and submit a payment for the open part of one invoice."""
    if invoice_entity not in INVOICE_ENTITIES.values():
        raise errors.ValidationError(
            f"Unknown invoice entity {invoice_entity!r}",
            field_errors=[{"field": "invoice_entity", "message": "unknown invoice entity"}],
        )
    engine = _engine(ctx, tx, registries)
    invoice = await read_document(engine, invoice_entity, invoice_id)
    if int(invoice.get("docstatus", 0)) != 1:
        raise errors.ValidationError(
            f"Invalid payment: {invoice['name']} is not submitted",
            field_errors=[{"field": "invoice", "message": "submit the invoice first"}],
        )
    outstanding = to_decimal(invoice.get("outstanding_amount"))
    if outstanding < 0:
        raise errors.ValidationError(
            "Invalid payment: the invoice outstanding amount is negative",
            field_errors=[{"field": "amount", "message": "invoice outstanding is invalid"}],
        )
    amount = to_decimal(body.amount)
    allocated = min(amount, outstanding)
    payment_type = RECEIVE if invoice_entity == SALES_INVOICE else PAY
    party_field = "customer" if payment_type == RECEIVE else "supplier"
    values: dict[str, Any] = {
        "payment_type": payment_type,
        "party": str(invoice[party_field]),
        "posting_date": body.posting_date.isoformat(),
        "payment_account": str(body.payment_account),
        "amount": format(amount, "f"),
        "currency_code": str(invoice["currency_code"]),
    }
    if body.reference is not None and body.reference.strip() != "":
        values["reference"] = body.reference.strip()
    if body.bank_account is not None:
        values["bank_account"] = str(body.bank_account)
    if body.exchange_rate is not None:
        values["exchange_rate"] = format(body.exchange_rate, "f")
    if allocated > 0:
        values["allocations"] = [
            {
                "invoice_type": INVOICE_LABELS[invoice_entity],
                "invoice": str(invoice_id),
                "invoice_name": str(invoice["name"]),
                "allocated_amount": format(allocated, "f"),
            }
        ]
    created = await create_document(engine, PAYMENT_ENTRY, values)
    submitted = await submit_document(
        engine, PAYMENT_ENTRY, UUID(str(created["id"])), {"version": created["version"]}
    )
    refreshed = await read_document(engine, invoice_entity, invoice_id)
    return {"payment": submitted, "invoice": refreshed}


@router.post(
    "/statements/import",
    response_model=ImportResponse,
    summary="Import a mapped CSV bank statement (idempotent)",
    operation_id="payments_import_statement",
    responses={
        400: {"description": "Bad mapping, bad row, inactive bank account or currency mismatch"},
        403: {"description": "No statement/line create grant or no bank account read grant"},
        404: {"description": "Unknown bank account in this tenant"},
    },
)
async def import_statement_route(
    body: StatementImportRequest,
    ctx: StatementWrite,
    line_create: StatementLineCreate,
    tx: TransactionContext,
    registries: RegistriesContext,
) -> ImportResponse:
    """Import a CSV batch; re-importing the same file returns the same statement."""
    engine = _engine(ctx, tx, registries)
    bank = await read_document(engine, BANK_ACCOUNT, body.bank_account)
    if (
        body.currency_code is not None
        and str(body.currency_code).upper() != str(bank["currency_code"]).upper()
    ):
        raise errors.ValidationError(
            "Invalid statement import: the currency differs from the bank account",
            field_errors=[{"field": "currency_code", "message": "must match the bank account"}],
        )
    service = registries.services.optional(INVOICE_SERVICE)
    info = (
        await service.currency_info(
            tx.connection,
            tenant_id=engine.tenant_id,
            features=engine.features,
            code=str(bank["currency_code"]),
        )
        if service is not None
        else None
    )
    max_places = info[0] if info is not None else DEFAULT_PLACES
    result = await import_statement(
        engine,
        bank_account_id=body.bank_account,
        statement_date=body.statement_date,
        opening_balance=body.opening_balance,
        closing_balance=body.closing_balance,
        csv_text=body.csv_text,
        mapping=body.mapping,
        delimiter=body.delimiter,
        date_format=body.date_format,
        decimal_separator=body.decimal_separator,
        thousands_separator=body.thousands_separator,
        max_places=max_places,
        source_file_name=body.source_file_name,
        period_start=body.period_start,
        period_end=body.period_end,
    )
    return ImportResponse(
        statement=result.statement, created=result.created, line_count=result.line_count
    )


@router.get(
    "/reconciliation",
    summary="Bank statement lines, candidates and the GL/statement difference",
    operation_id="payments_reconciliation",
    responses={
        403: {"description": "No statement-line read grant"},
        404: {"description": "Unknown bank account or statement in this tenant"},
    },
)
async def reconciliation(
    ctx: StatementLineRead,
    payment_read: PaymentRead,
    tx: TransactionContext,
    registries: RegistriesContext,
    bank_account: Annotated[UUID, Query(description="Bank account master id")],
    statement: Annotated[UUID | None, Query(description="Statement id (default: latest)")] = None,
) -> dict[str, Any]:
    """Two-pane reconciliation data plus the as-of balance difference."""
    engine = _engine(ctx, tx, registries)
    context = await matching.reconciliation_context(
        tx.connection,
        tenant_id=engine.tenant_id,
        bank_account_id=bank_account,
        statement_id=statement,
    )
    account = UUID(str(context["bank_account"]["account"]))
    bank_currency = str(context["bank_account"]["currency_code"])
    closing = (
        to_decimal(context["statement"]["closing_balance"])
        if context["statement"] is not None
        else Decimal(0)
    )
    as_of = None
    if context["statement"] is not None:
        as_of = context["statement"].get("period_end") or context["statement"]["statement_date"]
        if not isinstance(as_of, date):
            as_of = date.fromisoformat(str(as_of))
    service = registries.services.optional(INVOICE_SERVICE)
    info = (
        await service.currency_info(
            tx.connection,
            tenant_id=engine.tenant_id,
            features=engine.features,
            code=bank_currency,
        )
        if service is not None
        else None
    )
    places = info[0] if info is not None else DEFAULT_PLACES

    def _money(value: Decimal) -> str:
        return format(round_money(value, places=places), "f")

    posting_service = registries.services.optional(POSTING_SERVICE)
    summary: dict[str, Any] = {
        "statement_closing_balance": _money(closing),
        "unmatched_amount": context["unmatched_amount"],
        "currency_code": bank_currency,
        "places": places,
        "as_of": as_of.isoformat() if as_of is not None else None,
        "gl_available": posting_service is not None,
        "gl_balance": None,
        "difference": None,
        "unavailable_reason": None,
    }
    if posting_service is None:
        summary["unavailable_reason"] = "accounting.posting is unavailable"
    else:
        gl_base = (
            await posting_service.get_balance_as_of(
                tx.connection,
                tenant_id=engine.tenant_id,
                account=account,
                as_of=as_of,
            )
            if as_of is not None
            else await posting_service.get_balance(
                tx.connection, tenant_id=engine.tenant_id, account=account
            )
        )
        if service is None:
            summary["unavailable_reason"] = "invoicing.invoices is unavailable"
            context["summary"] = summary
            return context
        base = await service.base_currency(tx.connection, tenant_id=engine.tenant_id)
        gl_bank = gl_base
        if bank_currency != base:
            quote: Decimal | None = await service.quote_rate(
                tx.connection,
                tenant_id=engine.tenant_id,
                features=engine.features,
                from_code=bank_currency,
                to_code=base,
                on_date=as_of or date.today(),
            )
            if quote is None:
                summary["unavailable_reason"] = "no exchange rate for the statement date"
                context["summary"] = summary
                return context
            gl_bank = gl_base / Decimal(str(quote))
        summary["gl_balance"] = _money(gl_bank)
        summary["difference"] = _money(gl_bank - closing)
    context["summary"] = summary
    return context


@router.post(
    "/statement-lines/{line_id}/match",
    summary="Match a statement line to a submitted payment",
    operation_id="payments_match_statement_line",
    responses={
        400: {"description": "Direction, currency, bank account, amount or lifecycle refusal"},
        404: {"description": "Unknown line or payment in this tenant"},
    },
)
async def match_statement_line(
    line_id: UUID,
    body: MatchRequest,
    ctx: StatementLineWrite,
    payment_read: PaymentRead,
    tx: TransactionContext,
    registries: RegistriesContext,
) -> dict[str, Any]:
    """Lock the line and payment, then store the match atomically."""
    engine = _engine(ctx, tx, registries)
    line = await matching.match_statement_line(
        tx.connection,
        tenant_id=engine.tenant_id,
        line_id=line_id,
        payment_entry_id=body.payment_entry,
    )
    return {"line": line}


@router.post(
    "/statement-lines/{line_id}/unmatch",
    summary="Un-match a statement line",
    operation_id="payments_unmatch_statement_line",
    responses={404: {"description": "Unknown line in this tenant"}},
)
async def unmatch_statement_line(
    line_id: UUID,
    ctx: StatementLineWrite,
    tx: TransactionContext,
    registries: RegistriesContext,
) -> dict[str, Any]:
    """Clear the line's payment link; the line becomes unmatched again."""
    engine = _engine(ctx, tx, registries)
    line = await matching.unmatch_statement_line(
        tx.connection, tenant_id=engine.tenant_id, line_id=line_id
    )
    return {"line": line}


@router.post(
    "/statement-lines/{line_id}/create-payment",
    summary="Create a payment from a statement line",
    operation_id="payments_create_payment_from_line",
    responses={
        400: {"description": "Line already matched or invalid payment values"},
        403: {"description": "No payment create grant"},
        404: {"description": "Unknown line in this tenant"},
    },
)
async def create_payment_from_line(
    line_id: UUID,
    body: CreatePaymentFromLineRequest,
    ctx: PaymentCreate,
    line_read: StatementLineRead,
    tx: TransactionContext,
    registries: RegistriesContext,
) -> dict[str, Any]:
    """Create, submit and match a payment for the statement line."""
    engine = _engine(ctx, tx, registries)
    line = await tx.connection.fetchrow(
        "SELECT * FROM payments.bank_statement_line"
        " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
        line_id,
        engine.tenant_id,
    )
    if line is None:
        raise errors.NotFound(f"Unknown statement line {line_id} in this tenant")
    if line["payment_entry"] is not None:
        raise errors.ValidationError(
            "Invalid payment: the statement line is already matched",
            field_errors=[{"field": "payment_entry", "message": "un-match the line first"}],
        )
    statement = await tx.connection.fetchrow(
        "SELECT * FROM payments.bank_statement WHERE id = $1 AND tenant_id = $2"
        " AND deleted_at IS NULL",
        line["statement"],
        engine.tenant_id,
    )
    if statement is None:
        raise errors.NotFound(f"Unknown statement {line['statement']} in this tenant")
    bank = await read_document(engine, BANK_ACCOUNT, UUID(str(line["bank_account"])))
    amount = abs(to_decimal(line["amount"]))
    payment_type = RECEIVE if to_decimal(line["amount"]) > 0 else PAY
    values: dict[str, Any] = {
        "payment_type": payment_type,
        "party": body.party or str(line["description"]),
        "posting_date": str(line["line_date"]),
        "payment_account": str(bank["account"]),
        "bank_account": str(bank["id"]),
        "amount": format(amount, "f"),
        "currency_code": str(line["currency_code"]),
        "reference": line["reference"] or str(line["description"]),
    }
    created = await create_document(engine, PAYMENT_ENTRY, values)
    submitted = await submit_document(
        engine, PAYMENT_ENTRY, UUID(str(created["id"])), {"version": created["version"]}
    )
    matched = await matching.match_statement_line(
        tx.connection,
        tenant_id=engine.tenant_id,
        line_id=line_id,
        payment_entry_id=UUID(str(submitted["id"])),
    )
    return {"payment": submitted, "line": matched}
