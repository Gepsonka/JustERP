"""Accounting API routes: ledger reads, statements and period closing.

``router`` holds the module's custom endpoints; the API mounts it under
``/api/v1/m/accounting`` plus the stable ``api_prefix``
(``/api/v1/accounting``) with the router-level auth, tenant, rate-limit
and enablement guard, so the routes below only declare their own grants
(``ARCHITECTURE.md`` §9.11, §10.6).

``GET /trial_balance`` and ``GET /balance`` answer from posted entries
through the ``accounting.posting`` service — other modules call the same
service, so the routes and the consumers can never disagree. The
financial statements (issue #62) live under ``/statements``: trial
balance with opening/movement/closing columns, profit and loss, balance
sheet, paged drill-down and plain CSV downloads. Every statement route
needs read on ``accounting.GLEntry`` — a caller who cannot see the
ledger cannot see the statements built from it either; a CSV also needs
``export`` there (issue #492). Closing and
reopening are permissioned at the route (Accounts Manager closes; the
standard audit trail logs who did it and when).
"""

from __future__ import annotations

import csv
import io
import itertools
import re
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Annotated, Any, Protocol, cast
from uuid import UUID

import asyncpg
from erp_core import errors as core_errors
from erp_core.deps import CurrentContext, RequestContext, TransactionContext
from erp_core.modules.features import FeaturesView
from erp_core.permissions import require_permission
from erp_core.sdk import EngineHandle, EngineRegistries, get_engine_registries, read_document
from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, Field

from erp_accounting import service as gl_service
from erp_accounting import statements as gl_statements
from erp_accounting.posting import ACCOUNT, FISCAL_YEAR
from erp_accounting.service import POSTING_SERVICE, PostingService

#: Module router with paths relative to the mount point (``ARCHITECTURE.md``
#: §10.6): authentication, tenant scoping, rate limits and the per-tenant
#: enablement guard come from the mount itself, so routes only declare
#: their permission grants.
router = APIRouter()

RegistriesContext = Annotated[EngineRegistries, Depends(get_engine_registries)]

ReadGrant = Annotated[
    CurrentContext, Depends(require_permission("accounting.AccountBalance", "read"))
]
StatementReadGrant = Annotated[
    CurrentContext, Depends(require_permission("accounting.GLEntry", "read"))
]
_require_statement_export = require_permission("accounting.GLEntry", "export")


async def _export_grant(ctx: StatementReadGrant, tx: TransactionContext) -> RequestContext:
    """``export`` on top of the read grant: a CSV leaves with everything in it."""
    return await _require_statement_export(ctx, tx)


async def _may_export(ctx: StatementReadGrant, tx: TransactionContext) -> bool:
    """Whether the caller may have the statement as a file (for the page's button)."""
    try:
        await _require_statement_export(ctx, tx)
    except core_errors.PermissionDenied:
        return False
    return True


StatementExportGrant = Annotated[RequestContext, Depends(_export_grant)]
MayExport = Annotated[bool, Depends(_may_export)]
PeriodWriteGrant = Annotated[
    CurrentContext, Depends(require_permission("accounting.FiscalPeriod", "write"))
]
YearWriteGrant = Annotated[
    CurrentContext, Depends(require_permission("accounting.FiscalYear", "write"))
]


class TrialBalanceRow(BaseModel):
    """One account's debit/credit sums (decimals as strings, never float)."""

    model_config = {"extra": "ignore"}

    account: str = Field(description="Account id")
    account_code: str = Field(description="Account code")
    account_name: str = Field(description="Account name")
    root_type: str = Field(description="Asset, Liability, Equity, Income or Expense")
    account_type: str = Field(description="receivable, payable, bank, cash, stock, tax, ...")
    debit: str = Field(description="Summed debit (decimal as string)")
    credit: str = Field(description="Summed credit (decimal as string)")


class TrialBalanceResponse(BaseModel):
    """Trial balance: every account with postings in scope, plus totals."""

    model_config = {"extra": "ignore"}

    rows: list[TrialBalanceRow] = Field(description="One row per account with postings")
    total_debit: str = Field(description="Column total (decimal as string)")
    total_credit: str = Field(description="Column total (decimal as string)")


class BalanceResponse(BaseModel):
    """Net balance (debit minus credit) of one account and its subtree."""

    model_config = {"extra": "ignore"}

    account: str = Field(description="Account id")
    balance: str = Field(description="Account balance (decimal as string)")
    subtree_balance: str = Field(description="Account plus descendants (decimal as string)")


class PeriodResponse(BaseModel):
    """A fiscal period id and its closed flag after a transition."""

    model_config = {"extra": "ignore"}

    id: str = Field(description="Period id")
    is_closed: bool = Field(description="Closed flag after the transition")


class YearCloseResponse(BaseModel):
    """Year-end closing result: the closing journal and the closed year."""

    model_config = {"extra": "ignore"}

    fiscal_year: str = Field(description="Fiscal year id")
    closing_entry: str | None = Field(
        default=None, description="Submitted closing Journal Entry id (none when nothing to close)"
    )
    is_closed: bool = Field(description="Closed flag after the transition")


def _fmt(value: object) -> str:
    """Serialize a decimal without exponent notation (issue #59 review).

    ``str(Decimal)`` emits ``1.0E+5`` past five digits; money travels as
    plain fixed-point strings, never floats and never exponents.
    """
    return format(Decimal(str(value)), "f")


def _engine(
    ctx: CurrentContext, tx: TransactionContext, registries: EngineRegistries
) -> EngineHandle:
    """Engine handle for module routes (same shape as the generic routes)."""
    return EngineHandle(
        tx=tx,
        registries=registries,
        tenant_id=UUID(ctx.tenant_id),
        user_id=UUID(ctx.user_id),
        roles=tuple(ctx.roles),
    )


async def _service(registries: EngineRegistries) -> PostingService:
    """The ``accounting.posting`` service, resolved through the registry.

    The module provides it at startup; resolving (instead of importing a
    singleton) keeps the route on the same instance every other module
    sees through ``ctx.services.optional``.
    """
    provided = registries.services.optional(POSTING_SERVICE)
    if provided is None:  # pragma: no cover - wiring is verified at startup
        return PostingService()
    # No isinstance check: tenant overlays may substitute a compatible
    # service behind the same name, and the route must keep working.
    return provided  # type: ignore[no-any-return]


@router.get(
    "/trial_balance",
    response_model=TrialBalanceResponse,
    summary="Trial balance over posted entries",
    operation_id="accounting_trial_balance",
    responses={
        403: {"description": "No read grant on account balances"},
    },
)
async def trial_balance(
    ctx: ReadGrant,
    tx: TransactionContext,
    registries: RegistriesContext,
    as_of: Annotated[date | None, Query(description="Cap posting dates at this day")] = None,
    fiscal_year: Annotated[UUID | None, Query(description="Scope to one fiscal year")] = None,
) -> TrialBalanceResponse:
    """Per-account debit/credit sums, optionally as of a date or one year.

    Reads posted entries (not the cache) so the scope filters exactly;
    the column totals always agree — unbalanced vouchers cannot commit.
    """
    svc = await _service(registries)
    rows = await svc.get_trial_balance(
        tx.connection, tenant_id=UUID(ctx.tenant_id), as_of=as_of, fiscal_year_id=fiscal_year
    )
    total_debit = sum((row.debit for row in rows), Decimal(0))
    total_credit = sum((row.credit for row in rows), Decimal(0))
    return TrialBalanceResponse(
        rows=[
            TrialBalanceRow(
                account=str(row.account),
                account_code=row.account_code,
                account_name=row.account_name,
                root_type=row.root_type,
                account_type=row.account_type,
                debit=_fmt(row.debit),
                credit=_fmt(row.credit),
            )
            for row in rows
        ],
        total_debit=_fmt(total_debit),
        total_credit=_fmt(total_credit),
    )


@router.get(
    "/balance",
    response_model=BalanceResponse,
    summary="Balance of one account and its subtree",
    operation_id="accounting_account_balance",
    responses={
        400: {"description": "Missing or invalid account id"},
        403: {"description": "No read grant on account balances"},
        404: {"description": "Unknown account in this tenant"},
    },
)
async def account_balance(
    ctx: ReadGrant,
    tx: TransactionContext,
    registries: RegistriesContext,
    account: Annotated[UUID, Query(description="Account id")],
) -> BalanceResponse:
    """Net balance (debit minus credit) of one account and its subtree.

    The account loads through the generic read, so another tenant's
    account reads as 404 exactly like every other lookup; the subtree
    walks the chart with the same CTE shape the ``descendant_of``
    filter compiles to.
    """
    engine = _engine(ctx, tx, registries)
    await read_document(engine, ACCOUNT, account)
    svc = await _service(registries)
    net = await svc.get_balance(tx.connection, tenant_id=UUID(ctx.tenant_id), account=account)
    subtree = await svc.get_subtree_balance(
        tx.connection, tenant_id=UUID(ctx.tenant_id), account=account
    )
    return BalanceResponse(account=str(account), balance=_fmt(net), subtree_balance=_fmt(subtree))


@router.post(
    "/periods/generate",
    response_model=list[str],
    summary="Generate the monthly periods of a fiscal year",
    operation_id="accounting_generate_periods",
    responses={
        403: {"description": "No write grant on fiscal periods"},
        404: {"description": "Unknown fiscal year in this tenant"},
    },
)
async def generate_periods(
    ctx: PeriodWriteGrant,
    tx: TransactionContext,
    fiscal_year: Annotated[UUID, Query(description="Fiscal year id")],
) -> list[str]:
    """Create the twelve monthly periods of a year (idempotent).

    Existing months are left alone, so re-running after a tenant edits
    a period never clobbers it.
    """
    ids = await gl_service.generate_periods(
        tx.connection, tenant_id=UUID(ctx.tenant_id), fiscal_year_id=fiscal_year
    )
    return [str(period_id) for period_id in ids]


@router.post(
    "/periods/{period_id}/close",
    response_model=PeriodResponse,
    summary="Close one fiscal period",
    operation_id="accounting_close_period",
    responses={
        400: {"description": "An earlier period is still open"},
        403: {"description": "No write grant on fiscal periods"},
        404: {"description": "Unknown period in this tenant"},
    },
)
async def close_period(
    ctx: PeriodWriteGrant,
    tx: TransactionContext,
    period_id: UUID,
) -> PeriodResponse:
    """Close one period; every earlier period of the year closes first."""
    await gl_service.close_period(tx.connection, tenant_id=UUID(ctx.tenant_id), period_id=period_id)
    return PeriodResponse(id=str(period_id), is_closed=True)


@router.post(
    "/periods/{period_id}/reopen",
    response_model=PeriodResponse,
    summary="Reopen one closed fiscal period",
    operation_id="accounting_reopen_period",
    responses={
        403: {"description": "No write grant on fiscal periods"},
        404: {"description": "Unknown period in this tenant"},
    },
)
async def reopen_period(
    ctx: PeriodWriteGrant,
    tx: TransactionContext,
    period_id: UUID,
) -> PeriodResponse:
    """Reopen one period explicitly (permissioned, audit-logged)."""
    await gl_service.reopen_period(
        tx.connection, tenant_id=UUID(ctx.tenant_id), period_id=period_id
    )
    return PeriodResponse(id=str(period_id), is_closed=False)


@router.post(
    "/years/{year_id}/close",
    response_model=YearCloseResponse,
    summary="Close a fiscal year with a closing journal",
    operation_id="accounting_close_year",
    responses={
        400: {"description": "An open period remains, or no retained-earnings account"},
        403: {"description": "No write grant on fiscal years"},
        404: {"description": "Unknown fiscal year in this tenant"},
    },
)
async def close_year(
    ctx: YearWriteGrant,
    tx: TransactionContext,
    registries: RegistriesContext,
    year_id: UUID,
    retained_earnings_account: Annotated[UUID, Query(description="Retained-earnings account id")],
) -> YearCloseResponse:
    """Close a fiscal year: every period closed, then a closing journal.

    Computes the year's Income/Expense nets, submits one closing Journal
    Entry (each balance to zero, offset against retained earnings), and
    marks the year closed with the closer and timestamp. A year with no
    income/expense postings closes with no journal. Reopening is
    explicit (``POST /years/{id}/reopen``), permissioned and audit-logged.
    """
    engine = _engine(ctx, tx, registries)
    result = await gl_service.close_fiscal_year(
        engine,
        year_id,
        retained_earnings_account,
        UUID(ctx.user_id),
    )
    # The year itself was just closed: it is closed.
    return YearCloseResponse(
        fiscal_year=str(result.fiscal_year),
        closing_entry=str(result.closing_entry) if result.closing_entry else None,
        is_closed=True,
    )


@router.post(
    "/years/{year_id}/reopen",
    response_model=YearCloseResponse,
    summary="Reopen a closed fiscal year",
    operation_id="accounting_reopen_year",
    responses={
        403: {"description": "No write grant on fiscal years"},
        404: {"description": "Unknown fiscal year in this tenant"},
    },
)
async def reopen_year(
    ctx: YearWriteGrant,
    tx: TransactionContext,
    registries: RegistriesContext,
    year_id: UUID,
    cancel_closing_entry: Annotated[
        bool, Query(description="Cancel the closing journal as well")
    ] = False,
) -> YearCloseResponse:
    """Reopen a closed year explicitly (permissioned, audit-logged).

    The closing journal stays posted unless ``cancel_closing_entry`` is
    set, in which case it is cancelled (appending reversals, never
    edits) — reopening never deletes the audit trail.
    """
    engine = _engine(ctx, tx, registries)
    result = await gl_service.reopen_fiscal_year(
        engine, year_id, cancel_closing_entry=cancel_closing_entry
    )
    return YearCloseResponse(
        fiscal_year=str(result.fiscal_year), closing_entry=None, is_closed=False
    )


class FiscalPeriodStatus(BaseModel):
    """One period with its closing state (read-only fields included)."""

    model_config = {"extra": "ignore"}

    id: str = Field(description="Period id")
    period_name: str = Field(description="Period name")
    start_date: str = Field(description="Start date")
    end_date: str = Field(description="End date")
    is_closed: bool = Field(description="Closed flag")


class FiscalYearStatus(BaseModel):
    """A fiscal year with its closing state and periods (read-only included).

    The generic reads omit read-only fields, so the year list shows a
    blank Closed column; this route is the screens' source of closing
    state (issue #59 review).
    """

    model_config = {"extra": "ignore"}

    id: str = Field(description="Fiscal year id")
    year_name: str = Field(description="Fiscal year")
    start_date: str = Field(description="Start date")
    end_date: str = Field(description="End date")
    is_closed: bool = Field(description="Closed flag")
    closed_by: str | None = Field(default=None, description="Who closed the year")
    closed_at: str | None = Field(default=None, description="When the year closed")
    periods: list[FiscalPeriodStatus] = Field(description="Monthly periods in order")


@router.get(
    "/years/{year_id}/status",
    response_model=FiscalYearStatus,
    summary="Fiscal year closing state with its periods",
    operation_id="accounting_year_status",
    responses={
        403: {"description": "No read grant on fiscal years"},
        404: {"description": "Unknown fiscal year in this tenant"},
    },
)
async def year_status(
    ctx: Annotated[CurrentContext, Depends(require_permission("accounting.FiscalYear", "read"))],
    tx: TransactionContext,
    year_id: UUID,
) -> FiscalYearStatus:
    """Closing state of one year with its periods, read-only fields included."""
    tenant_id = UUID(ctx.tenant_id)
    year = await tx.connection.fetchrow(
        "SELECT id, year_name, start_date, end_date, is_closed, closed_by, closed_at"
        " FROM accounting.fiscal_year"
        " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
        year_id,
        tenant_id,
    )
    if year is None:
        raise core_errors.NotFound(f"Unknown {FISCAL_YEAR} {year_id} in this tenant")
    period_rows = await tx.connection.fetch(
        "SELECT id, period_name, start_date, end_date, is_closed"
        " FROM accounting.fiscal_period"
        " WHERE tenant_id = $1 AND fiscal_year = $2 AND deleted_at IS NULL"
        " ORDER BY start_date",
        tenant_id,
        year_id,
    )
    return FiscalYearStatus(
        id=str(year["id"]),
        year_name=str(year["year_name"]),
        start_date=str(year["start_date"]),
        end_date=str(year["end_date"]),
        is_closed=bool(year["is_closed"]),
        closed_by=str(year["closed_by"]) if year["closed_by"] else None,
        closed_at=year["closed_at"].isoformat() if year["closed_at"] else None,
        periods=[
            FiscalPeriodStatus(
                id=str(row["id"]),
                period_name=str(row["period_name"]),
                start_date=str(row["start_date"]),
                end_date=str(row["end_date"]),
                is_closed=bool(row["is_closed"]),
            )
            for row in period_rows
        ],
    )


# ---------------------------------------------------------------------------
# Financial statements (issue #62): trial balance, profit and loss, balance
# sheet, period comparison, drill-down and CSV downloads.
# ---------------------------------------------------------------------------

FiscalYearQuery = Annotated[UUID | None, Query(description="Scope to one fiscal year")]
FiscalPeriodQuery = Annotated[UUID | None, Query(description="Scope to one fiscal period")]
FromDateQuery = Annotated[date | None, Query(description="Range start (inclusive)")]
ToDateQuery = Annotated[date | None, Query(description="Range end (inclusive)")]
AsOfQuery = Annotated[date | None, Query(description="Statement position at this day")]
CompareQuery = Annotated[
    str | None,
    Query(description="Add a comparison column: previous_period or previous_year"),
]
PeriodsQuery = Annotated[
    list[str] | None,
    Query(
        description=(
            "Custom columns: from:to ranges for the trial balance and P&L,"
            " YYYY-MM-DD as-of dates for the balance sheet"
        )
    ),
]


class StatementPeriodResponse(BaseModel):
    """One statement column: a period range or a balance-sheet as-of date."""

    model_config = {"extra": "ignore"}

    label: str = Field(description="Stable English column label (CSV/data)")
    label_code: str = Field(default="range", description="Translation code: as_of, date or range")
    label_args: dict[str, str] = Field(
        default_factory=dict, description="ISO dates for the translated label"
    )
    start_date: str | None = Field(default=None, description="Range start (None for as-of)")
    end_date: str = Field(description="Range end or as-of date")


class StatementChangeResponse(BaseModel):
    """Change of a line from the previous column (absolute and percent)."""

    model_config = {"extra": "ignore"}

    absolute: str = Field(description="Current minus previous (decimal as string)")
    percent: str | None = Field(
        default=None, description="Percent change, None when the previous amount is zero"
    )


class TrialBalanceStatementRow(BaseModel):
    """One trial-balance account with opening, movement and closing columns."""

    model_config = {"extra": "ignore"}

    account: str = Field(description="Account id")
    account_code: str = Field(description="Account code")
    account_name: str = Field(description="Account name")
    root_type: str = Field(description="Asset, Liability, Equity, Income or Expense")
    account_type: str = Field(description="Operational account type")
    parent_account: str | None = Field(default=None, description="Parent group account id")
    is_group: bool = Field(description="Whether the account is a group")
    depth: int = Field(description="Tree depth in the statement")
    opening_debit: list[str] = Field(description="Opening debit per column")
    opening_credit: list[str] = Field(description="Opening credit per column")
    period_debit: list[str] = Field(description="Period movement debit per column")
    period_credit: list[str] = Field(description="Period movement credit per column")
    period_net: list[str] = Field(description="Operating movement debit minus credit per column")
    closing_debit: list[str] = Field(description="Closing debit per column")
    closing_credit: list[str] = Field(description="Closing credit per column")
    closing_net: list[str] = Field(description="Closing debit minus credit per column")
    changes: list[StatementChangeResponse | None] = Field(
        description="Change in closing net versus the previous column (first is None)"
    )


class TrialBalanceStatementResponse(BaseModel):
    """Trial balance with opening, movement and closing totals per column."""

    model_config = {"extra": "ignore"}

    kind: str = Field(default="trial_balance", description="Statement kind")
    currency: str | None = Field(default=None, description="Ledger base currency when known")
    can_export: bool = Field(default=False, description="Whether the caller may download it as CSV")
    columns: list[StatementPeriodResponse] = Field(description="Statement columns in order")
    rows: list[TrialBalanceStatementRow] = Field(description="Account rows in tree order")
    total_opening_debit: list[str] = Field(description="Opening debit totals per column")
    total_opening_credit: list[str] = Field(description="Opening credit totals per column")
    total_period_debit: list[str] = Field(description="Movement debit totals per column")
    total_period_credit: list[str] = Field(description="Movement credit totals per column")
    total_closing_debit: list[str] = Field(description="Closing debit totals per column")
    total_closing_credit: list[str] = Field(description="Closing credit totals per column")


class ProfitAndLossRow(BaseModel):
    """One profit-and-loss account or group with one amount per column."""

    model_config = {"extra": "ignore"}

    account: str = Field(description="Account id")
    account_code: str = Field(description="Account code")
    account_name: str = Field(description="Account name")
    root_type: str = Field(description="Income or Expense")
    account_type: str = Field(description="Operational account type")
    parent_account: str | None = Field(default=None, description="Parent group account id")
    is_group: bool = Field(description="Whether the account is a group")
    depth: int = Field(description="Tree depth in the statement")
    amounts: list[str] = Field(description="Normal-side amount per column")
    changes: list[StatementChangeResponse | None] = Field(
        description="Change versus the previous column (first is None)"
    )


class ProfitAndLossStatementResponse(BaseModel):
    """Profit and loss with income, expense and net totals per column."""

    model_config = {"extra": "ignore"}

    kind: str = Field(default="profit_loss", description="Statement kind")
    currency: str | None = Field(default=None, description="Ledger base currency when known")
    can_export: bool = Field(default=False, description="Whether the caller may download it as CSV")
    columns: list[StatementPeriodResponse] = Field(description="Statement columns in order")
    rows: list[ProfitAndLossRow] = Field(description="Account rows in tree order")
    income_total: list[str] = Field(description="Income totals per column")
    expense_total: list[str] = Field(description="Expense totals per column")
    net_profit: list[str] = Field(description="Income minus expense per column")
    net_profit_changes: list[StatementChangeResponse | None] = Field(
        description="Net profit change versus the previous column (first is None)"
    )


class BalanceSheetRow(BaseModel):
    """One balance-sheet account, group or the computed earnings line."""

    model_config = {"extra": "ignore"}

    account: str | None = Field(default=None, description="Account id (None when synthetic)")
    account_code: str | None = Field(default=None, description="Account code")
    account_name: str = Field(description="Account name")
    root_type: str = Field(description="Asset, Liability or Equity")
    account_type: str = Field(description="Operational account type")
    parent_account: str | None = Field(default=None, description="Parent group account id")
    is_group: bool = Field(description="Whether the account is a group")
    depth: int = Field(description="Tree depth in the statement")
    amounts: list[str] = Field(description="Normal-side amount per as-of column")
    changes: list[StatementChangeResponse | None] = Field(
        description="Change versus the previous column (first is None)"
    )
    synthetic: str | None = Field(
        default=None, description="Synthetic line kind (current_earnings) when not an account"
    )


class BalanceSheetStatementResponse(BaseModel):
    """Assets, liabilities and equity per as-of column with the equation check."""

    model_config = {"extra": "ignore"}

    kind: str = Field(default="balance_sheet", description="Statement kind")
    currency: str | None = Field(default=None, description="Ledger base currency when known")
    can_export: bool = Field(default=False, description="Whether the caller may download it as CSV")
    columns: list[StatementPeriodResponse] = Field(description="As-of columns in order")
    rows: list[BalanceSheetRow] = Field(description="Account rows in tree order")
    total_assets: list[str] = Field(description="Asset totals per column")
    total_liabilities: list[str] = Field(description="Liability totals per column")
    total_equity: list[str] = Field(
        description="Equity totals including current and prior unclosed earnings"
    )
    current_earnings: list[str] = Field(description="Current fiscal year unclosed P&L per column")
    prior_unclosed_earnings: list[str] = Field(
        description="Unclosed P&L from earlier fiscal years per column"
    )
    difference: list[str] = Field(description="Assets minus liabilities and equity per column")
    balanced: bool = Field(description="Whether every column satisfies the accounting equation")


class DrillDownVoucher(BaseModel):
    """The source voucher of one ledger row, for the link back."""

    model_config = {"extra": "ignore"}

    entity: str | None = Field(default=None, description="Source entity key")
    id: str | None = Field(default=None, description="Source document id")
    name: str | None = Field(default=None, description="Source document name when known")


class DrillDownEntry(BaseModel):
    """One general-ledger row behind a statement line."""

    model_config = {"extra": "ignore"}

    id: str = Field(description="GL entry id")
    posting_date: str = Field(description="Posting date")
    account: str = Field(description="Account id")
    account_code: str = Field(description="Account code")
    account_name: str = Field(description="Account name")
    root_type: str = Field(description="Account root type")
    debit: str = Field(description="Debit (decimal as string)")
    credit: str = Field(description="Credit (decimal as string)")
    transaction_currency: str | None = Field(default=None, description="Transaction currency")
    transaction_amount: str | None = Field(default=None, description="Transaction amount")
    exchange_rate: str | None = Field(default=None, description="Exchange rate")
    party_type: str | None = Field(default=None, description="Party type")
    party: str | None = Field(default=None, description="Party")
    remarks: str | None = Field(default=None, description="Remarks")
    is_reversal: bool = Field(description="Whether the row is a reversal")
    voucher: DrillDownVoucher = Field(description="Source voucher link")


class DrillDownResponse(BaseModel):
    """A page of ledger entries behind a statement line, with whole-set totals."""

    model_config = {"extra": "ignore"}

    account: str = Field(description="Account id")
    account_code: str = Field(description="Account code")
    account_name: str = Field(description="Account name")
    root_type: str = Field(description="Account root type")
    is_group: bool = Field(description="Whether the account is a group (subtree included)")
    from_date: str | None = Field(default=None, description="Range start filter")
    to_date: str | None = Field(default=None, description="Range end filter")
    total: int = Field(description="Rows in the whole filtered set")
    offset: int = Field(description="Page offset")
    limit: int = Field(description="Page size")
    total_debit: str = Field(description="Debit total of the whole filtered set")
    total_credit: str = Field(description="Credit total of the whole filtered set")
    net: str = Field(description="Debit minus credit of the whole filtered set")
    statement_amount: str = Field(
        description="The total in the account's normal statement direction"
    )
    exclude_closing: bool = Field(description="Whether year-end closing journals were excluded")
    items: list[DrillDownEntry] = Field(description="This page of ledger entries")


def _periods_response(
    periods: tuple[gl_statements.StatementPeriod, ...],
) -> list[StatementPeriodResponse]:
    """Serialize statement periods (dates as ISO strings, data not UI copy)."""

    def response(period: gl_statements.StatementPeriod) -> StatementPeriodResponse:
        if period.start_date is None:
            code, args = "as_of", {"date": period.end_date.isoformat()}
        elif period.start_date == period.end_date:
            code, args = "date", {"date": period.end_date.isoformat()}
        else:
            code, args = (
                "range",
                {
                    "from": period.start_date.isoformat(),
                    "to": period.end_date.isoformat(),
                },
            )
        return StatementPeriodResponse(
            label=period.label,
            label_code=code,
            label_args=args,
            start_date=period.start_date.isoformat() if period.start_date else None,
            end_date=period.end_date.isoformat(),
        )

    return [response(period) for period in periods]


def _change_entries(values: tuple[Decimal, ...]) -> list[StatementChangeResponse | None]:
    """Absolute and percentage change of every column over the previous one."""
    changes: list[StatementChangeResponse | None] = [None]
    for previous, current in itertools.pairwise(values):
        absolute = current - previous
        percent: str | None = None
        if previous != 0:
            percent = _fmt(
                (absolute / abs(previous) * Decimal(100)).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
            )
        changes.append(StatementChangeResponse(absolute=_fmt(absolute), percent=percent))
    return changes


class _BaseCurrencyProvider(Protocol):
    """The optional invoicing service surface this module calls."""

    async def base_currency(
        self,
        connection: asyncpg.Connection,
        *,
        tenant_id: UUID,
        services: Any = None,
        features: Any = None,
    ) -> str: ...


async def _statement_currency(
    tx: TransactionContext, registries: EngineRegistries, tenant_id: UUID
) -> str | None:
    """The tenant's base currency, only while invoicing is enabled.

    Invoicing owns Invoice Settings, the only place the base currency is
    configured; the feature dependency is declared in ``module.yaml``.
    A tenant without invoicing gets no currency code (the UI then shows
    the ledger's fixed two-place amounts without a symbol) — the
    process-wide service alone must never label another tenant's books.
    A savepoint keeps a missing table during a rolling upgrade from
    aborting the request transaction.
    """
    enabled_rows = await tx.connection.fetch(
        "SELECT module FROM meta.tenant_module WHERE tenant_id = $1 AND state = 'enabled'",
        tenant_id,
    )
    enabled = {str(row["module"]) for row in enabled_rows}
    view = FeaturesView(
        tenant_id=str(tenant_id),
        registry=registries.features,
        manifests=registries.manifests,
        enabled=enabled,
    )
    if not await view.available("invoicing.invoices"):
        return None
    provided = registries.services.optional("invoicing.invoices")
    if provided is None:
        return None
    service = cast("_BaseCurrencyProvider", provided)
    try:
        async with tx.connection.transaction():
            code = await service.base_currency(
                tx.connection, tenant_id=tenant_id, services=registries.services, features=view
            )
    except (asyncpg.UndefinedTableError, asyncpg.UndefinedColumnError):
        return None
    return str(code) if code else None


#: Spreadsheet formula starters an exported text cell must never lead with.
_FORMULA_PREFIXES = ("=", "+", "-", "@")
_NUMERIC_CELL = re.compile(r"^-?\d+(?:\.\d+)?$")


def _csv_safe(value: str) -> str:
    """Neutralize spreadsheet formula injection without mangling numbers.

    Account names are user data; a name starting with ``=`` (or the other
    OWASP starters) would execute in a spreadsheet. Negative money cells
    stay numeric. ``csv.writer`` handles quotes, commas and newlines.
    """
    if value and value[0] in _FORMULA_PREFIXES and _NUMERIC_CELL.match(value) is None:
        return f"'{value}"
    return value


def _csv_response(rows: list[list[str]], filename: str) -> Response:
    """A plain CSV download (the existing export mechanism runs as jobs).

    Headers are fixed English field labels, like the OpenAPI property
    names; the data cells are formula-neutralized.
    """
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerows([[_csv_safe(str(cell)) for cell in row] for row in rows])
    return Response(
        content=buffer.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get(
    "/statements/trial_balance",
    response_model=TrialBalanceStatementResponse,
    summary="Trial balance with opening, movement and closing columns",
    operation_id="accounting_statement_trial_balance",
    responses={403: {"description": "No read grant on general-ledger entries"}},
)
async def statement_trial_balance(
    ctx: StatementReadGrant,
    can_export: MayExport,
    tx: TransactionContext,
    registries: RegistriesContext,
    fiscal_year: FiscalYearQuery = None,
    fiscal_period: FiscalPeriodQuery = None,
    from_date: FromDateQuery = None,
    to_date: ToDateQuery = None,
    as_of: AsOfQuery = None,
    compare: CompareQuery = None,
    periods: PeriodsQuery = None,
) -> TrialBalanceStatementResponse:
    """Trial balance over posted entries, one column per period.

    Each row carries opening, period movement and closing debit/credit
    per column; group accounts subtotal their subtree. The column totals
    always agree, because unbalanced vouchers cannot commit.
    """
    tenant_id = UUID(ctx.tenant_id)
    columns = await gl_statements.resolve_periods(
        tx.connection,
        tenant_id=tenant_id,
        kind="trial_balance",
        fiscal_year_id=fiscal_year,
        fiscal_period_id=fiscal_period,
        from_date=from_date,
        to_date=to_date,
        as_of=as_of,
        compare=compare,
        custom_periods=periods,
    )
    svc = await _service(registries)
    report = await svc.get_trial_balance_statement(
        tx.connection, tenant_id=tenant_id, periods=columns
    )
    return TrialBalanceStatementResponse(
        currency=await _statement_currency(tx, registries, tenant_id),
        can_export=can_export,
        columns=_periods_response(report.periods),
        rows=[
            TrialBalanceStatementRow(
                account=str(row.account),
                account_code=row.account_code,
                account_name=row.account_name,
                root_type=row.root_type,
                account_type=row.account_type,
                parent_account=str(row.parent_account) if row.parent_account else None,
                is_group=row.is_group,
                depth=row.depth,
                opening_debit=[_fmt(value) for value in row.opening_debit],
                opening_credit=[_fmt(value) for value in row.opening_credit],
                period_debit=[_fmt(value) for value in row.period_debit],
                period_credit=[_fmt(value) for value in row.period_credit],
                period_net=[
                    _fmt(debit - credit)
                    for debit, credit in zip(row.period_debit, row.period_credit, strict=True)
                ],
                closing_debit=[_fmt(value) for value in row.closing_debit],
                closing_credit=[_fmt(value) for value in row.closing_credit],
                closing_net=[_fmt(value) for value in row.closing_net()],
                changes=_change_entries(row.closing_net()),
            )
            for row in report.rows
        ],
        total_opening_debit=[_fmt(value) for value in report.total_opening_debit],
        total_opening_credit=[_fmt(value) for value in report.total_opening_credit],
        total_period_debit=[_fmt(value) for value in report.total_period_debit],
        total_period_credit=[_fmt(value) for value in report.total_period_credit],
        total_closing_debit=[_fmt(value) for value in report.total_closing_debit],
        total_closing_credit=[_fmt(value) for value in report.total_closing_credit],
    )


@router.get(
    "/statements/profit_loss",
    response_model=ProfitAndLossStatementResponse,
    summary="Profit and loss over one or more periods",
    operation_id="accounting_statement_profit_loss",
    responses={403: {"description": "No read grant on general-ledger entries"}},
)
async def statement_profit_loss(
    ctx: StatementReadGrant,
    can_export: MayExport,
    tx: TransactionContext,
    registries: RegistriesContext,
    fiscal_year: FiscalYearQuery = None,
    fiscal_period: FiscalPeriodQuery = None,
    from_date: FromDateQuery = None,
    to_date: ToDateQuery = None,
    as_of: AsOfQuery = None,
    compare: CompareQuery = None,
    periods: PeriodsQuery = None,
) -> ProfitAndLossStatementResponse:
    """Income and expense over the requested periods, grouped by the chart.

    Income is credit minus debit, expense debit minus credit; the net
    result is income minus expense (negative is a loss). Group rows
    subtotal their children and every column carries the same accounts.
    """
    tenant_id = UUID(ctx.tenant_id)
    columns = await gl_statements.resolve_periods(
        tx.connection,
        tenant_id=tenant_id,
        kind="profit_loss",
        fiscal_year_id=fiscal_year,
        fiscal_period_id=fiscal_period,
        from_date=from_date,
        to_date=to_date,
        as_of=as_of,
        compare=compare,
        custom_periods=periods,
    )
    svc = await _service(registries)
    report = await svc.get_profit_and_loss(tx.connection, tenant_id=tenant_id, periods=columns)
    return ProfitAndLossStatementResponse(
        currency=await _statement_currency(tx, registries, tenant_id),
        can_export=can_export,
        columns=_periods_response(report.periods),
        rows=[
            ProfitAndLossRow(
                account=str(row.account),
                account_code=row.account_code,
                account_name=row.account_name,
                root_type=row.root_type,
                account_type=row.account_type,
                parent_account=str(row.parent_account) if row.parent_account else None,
                is_group=row.is_group,
                depth=row.depth,
                amounts=[_fmt(value) for value in row.amounts],
                changes=_change_entries(row.amounts),
            )
            for row in report.rows
        ],
        income_total=[_fmt(value) for value in report.income_total],
        expense_total=[_fmt(value) for value in report.expense_total],
        net_profit=[_fmt(value) for value in report.net_profit],
        net_profit_changes=_change_entries(report.net_profit),
    )


@router.get(
    "/statements/balance_sheet",
    response_model=BalanceSheetStatementResponse,
    summary="Balance sheet as of one or more dates",
    operation_id="accounting_statement_balance_sheet",
    responses={403: {"description": "No read grant on general-ledger entries"}},
)
async def statement_balance_sheet(
    ctx: StatementReadGrant,
    can_export: MayExport,
    tx: TransactionContext,
    registries: RegistriesContext,
    fiscal_year: FiscalYearQuery = None,
    fiscal_period: FiscalPeriodQuery = None,
    from_date: FromDateQuery = None,
    to_date: ToDateQuery = None,
    as_of: AsOfQuery = None,
    compare: CompareQuery = None,
    periods: PeriodsQuery = None,
) -> BalanceSheetStatementResponse:
    """Assets, liabilities and equity as of the requested dates.

    The unclosed income/expense balance appears as the computed current
    year earnings line, so the sheet balances before a year close and
    reports the same totals after it.
    """
    tenant_id = UUID(ctx.tenant_id)
    columns = await gl_statements.resolve_periods(
        tx.connection,
        tenant_id=tenant_id,
        kind="balance_sheet",
        fiscal_year_id=fiscal_year,
        fiscal_period_id=fiscal_period,
        from_date=from_date,
        to_date=to_date,
        as_of=as_of,
        compare=compare,
        custom_periods=periods,
    )
    svc = await _service(registries)
    report = await svc.get_balance_sheet(tx.connection, tenant_id=tenant_id, periods=columns)
    return BalanceSheetStatementResponse(
        currency=await _statement_currency(tx, registries, tenant_id),
        can_export=can_export,
        columns=_periods_response(report.periods),
        rows=[
            BalanceSheetRow(
                account=str(row.account) if row.account else None,
                account_code=row.account_code,
                account_name=row.account_name,
                root_type=row.root_type,
                account_type=row.account_type,
                parent_account=str(row.parent_account) if row.parent_account else None,
                is_group=row.is_group,
                depth=row.depth,
                amounts=[_fmt(value) for value in row.amounts],
                changes=_change_entries(row.amounts),
                synthetic=row.synthetic,
            )
            for row in report.rows
        ],
        total_assets=[_fmt(value) for value in report.total_assets],
        total_liabilities=[_fmt(value) for value in report.total_liabilities],
        total_equity=[_fmt(value) for value in report.total_equity],
        current_earnings=[_fmt(value) for value in report.current_earnings],
        prior_unclosed_earnings=[_fmt(value) for value in report.prior_unclosed_earnings],
        difference=[_fmt(value) for value in report.difference],
        balanced=all(report.balanced),
    )


@router.get(
    "/statements/drilldown",
    response_model=DrillDownResponse,
    summary="Ledger entries behind a statement line",
    operation_id="accounting_statement_drilldown",
    responses={
        403: {"description": "No read grant on general-ledger entries"},
        404: {"description": "Unknown account in this tenant"},
    },
)
async def statement_drilldown(
    ctx: StatementReadGrant,
    tx: TransactionContext,
    registries: RegistriesContext,
    account: Annotated[UUID, Query(description="Account (its subtree) to drill into")],
    from_date: FromDateQuery = None,
    to_date: ToDateQuery = None,
    limit: Annotated[int, Query(ge=1, le=500, description="Page size")] = 50,
    offset: Annotated[int, Query(ge=0, description="Page offset")] = 0,
    exclude_closing: Annotated[
        bool, Query(description="Drop year-end closing journals (P&L and TB movement)")
    ] = False,
) -> DrillDownResponse:
    """Paged ledger rows behind one account (the whole subtree for a group).

    The returned debit/credit totals cover the whole filtered set, not
    just the page, so the caller can check the statement line exactly.
    """
    tenant_id = UUID(ctx.tenant_id)
    svc = await _service(registries)
    page = await svc.get_statement_drilldown(
        tx.connection,
        tenant_id=tenant_id,
        account=account,
        from_date=from_date,
        to_date=to_date,
        limit=limit,
        offset=offset,
        exclude_closing=exclude_closing,
    )
    return DrillDownResponse(
        account=str(page.account),
        account_code=page.account_code,
        account_name=page.account_name,
        root_type=page.root_type,
        is_group=page.is_group,
        from_date=page.from_date.isoformat() if page.from_date else None,
        to_date=page.to_date.isoformat() if page.to_date else None,
        total=page.total,
        offset=page.offset,
        limit=page.limit,
        total_debit=_fmt(page.total_debit),
        total_credit=_fmt(page.total_credit),
        net=_fmt(page.net),
        statement_amount=_fmt(page.statement_amount),
        exclude_closing=page.exclude_closing,
        items=[
            DrillDownEntry(
                id=str(entry.id),
                posting_date=entry.posting_date.isoformat(),
                account=str(entry.account),
                account_code=entry.account_code,
                account_name=entry.account_name,
                root_type=entry.root_type,
                debit=_fmt(entry.debit),
                credit=_fmt(entry.credit),
                transaction_currency=entry.transaction_currency,
                transaction_amount=(
                    _fmt(entry.transaction_amount) if entry.transaction_amount is not None else None
                ),
                exchange_rate=(
                    _fmt(entry.exchange_rate) if entry.exchange_rate is not None else None
                ),
                party_type=entry.party_type,
                party=entry.party,
                remarks=entry.remarks,
                is_reversal=entry.is_reversal,
                voucher=DrillDownVoucher(
                    entity=entry.source_entity,
                    id=str(entry.source_id) if entry.source_id else None,
                    name=entry.voucher_name,
                ),
            )
            for entry in page.entries
        ],
    )


@router.get(
    "/statements/trial_balance/export",
    summary="Download the trial balance as CSV",
    operation_id="accounting_statement_trial_balance_export",
    response_class=Response,
    responses={
        200: {"content": {"text/csv": {}}},
        403: {"description": "No read and export grant on general-ledger entries"},
    },
)
async def statement_trial_balance_export(
    ctx: StatementExportGrant,
    tx: TransactionContext,
    registries: RegistriesContext,
    fiscal_year: FiscalYearQuery = None,
    fiscal_period: FiscalPeriodQuery = None,
    from_date: FromDateQuery = None,
    to_date: ToDateQuery = None,
    as_of: AsOfQuery = None,
    compare: CompareQuery = None,
    periods: PeriodsQuery = None,
) -> Response:
    """CSV of the trial balance, one row per account plus column totals."""
    tenant_id = UUID(ctx.tenant_id)
    columns = await gl_statements.resolve_periods(
        tx.connection,
        tenant_id=tenant_id,
        kind="trial_balance",
        fiscal_year_id=fiscal_year,
        fiscal_period_id=fiscal_period,
        from_date=from_date,
        to_date=to_date,
        as_of=as_of,
        compare=compare,
        custom_periods=periods,
    )
    svc = await _service(registries)
    report = await svc.get_trial_balance_statement(
        tx.connection, tenant_id=tenant_id, periods=columns
    )
    header = ["Code", "Account", "Root type"]
    for period in report.periods:
        header.extend(
            [
                f"{period.label} opening debit",
                f"{period.label} opening credit",
                f"{period.label} movement debit",
                f"{period.label} movement credit",
                f"{period.label} closing debit",
                f"{period.label} closing credit",
            ]
        )
    rows: list[list[str]] = [header]
    for row in report.rows:
        line = [row.account_code, row.account_name, row.root_type]
        for index in range(len(report.periods)):
            line.extend(
                [
                    _fmt(row.opening_debit[index]),
                    _fmt(row.opening_credit[index]),
                    _fmt(row.period_debit[index]),
                    _fmt(row.period_credit[index]),
                    _fmt(row.closing_debit[index]),
                    _fmt(row.closing_credit[index]),
                ]
            )
        rows.append(line)
    totals = ["", "Total", ""]
    for index in range(len(report.periods)):
        totals.extend(
            [
                _fmt(report.total_opening_debit[index]),
                _fmt(report.total_opening_credit[index]),
                _fmt(report.total_period_debit[index]),
                _fmt(report.total_period_credit[index]),
                _fmt(report.total_closing_debit[index]),
                _fmt(report.total_closing_credit[index]),
            ]
        )
    rows.append(totals)
    return _csv_response(rows, "trial-balance.csv")


@router.get(
    "/statements/profit_loss/export",
    summary="Download the profit and loss statement as CSV",
    operation_id="accounting_statement_profit_loss_export",
    response_class=Response,
    responses={
        200: {"content": {"text/csv": {}}},
        403: {"description": "No read and export grant on general-ledger entries"},
    },
)
async def statement_profit_loss_export(
    ctx: StatementExportGrant,
    tx: TransactionContext,
    registries: RegistriesContext,
    fiscal_year: FiscalYearQuery = None,
    fiscal_period: FiscalPeriodQuery = None,
    from_date: FromDateQuery = None,
    to_date: ToDateQuery = None,
    as_of: AsOfQuery = None,
    compare: CompareQuery = None,
    periods: PeriodsQuery = None,
) -> Response:
    """CSV of the profit and loss statement with its totals."""
    tenant_id = UUID(ctx.tenant_id)
    columns = await gl_statements.resolve_periods(
        tx.connection,
        tenant_id=tenant_id,
        kind="profit_loss",
        fiscal_year_id=fiscal_year,
        fiscal_period_id=fiscal_period,
        from_date=from_date,
        to_date=to_date,
        as_of=as_of,
        compare=compare,
        custom_periods=periods,
    )
    svc = await _service(registries)
    report = await svc.get_profit_and_loss(tx.connection, tenant_id=tenant_id, periods=columns)
    header = ["Code", "Account", "Root type", *(period.label for period in report.periods)]
    rows: list[list[str]] = [header]
    for row in report.rows:
        rows.append(
            [row.account_code, row.account_name, row.root_type]
            + [_fmt(value) for value in row.amounts]
        )
    rows.append(["", "Income total", "Income"] + [_fmt(value) for value in report.income_total])
    rows.append(["", "Expense total", "Expense"] + [_fmt(value) for value in report.expense_total])
    rows.append(["", "Net profit", "Net"] + [_fmt(value) for value in report.net_profit])
    return _csv_response(rows, "profit-and-loss.csv")


@router.get(
    "/statements/balance_sheet/export",
    summary="Download the balance sheet as CSV",
    operation_id="accounting_statement_balance_sheet_export",
    response_class=Response,
    responses={
        200: {"content": {"text/csv": {}}},
        403: {"description": "No read and export grant on general-ledger entries"},
    },
)
async def statement_balance_sheet_export(
    ctx: StatementExportGrant,
    tx: TransactionContext,
    registries: RegistriesContext,
    fiscal_year: FiscalYearQuery = None,
    fiscal_period: FiscalPeriodQuery = None,
    from_date: FromDateQuery = None,
    to_date: ToDateQuery = None,
    as_of: AsOfQuery = None,
    compare: CompareQuery = None,
    periods: PeriodsQuery = None,
) -> Response:
    """CSV of the balance sheet, its current-earnings line and the check."""
    tenant_id = UUID(ctx.tenant_id)
    columns = await gl_statements.resolve_periods(
        tx.connection,
        tenant_id=tenant_id,
        kind="balance_sheet",
        fiscal_year_id=fiscal_year,
        fiscal_period_id=fiscal_period,
        from_date=from_date,
        to_date=to_date,
        as_of=as_of,
        compare=compare,
        custom_periods=periods,
    )
    svc = await _service(registries)
    report = await svc.get_balance_sheet(tx.connection, tenant_id=tenant_id, periods=columns)
    header = ["Code", "Account", "Root type", *(period.label for period in report.periods)]
    rows: list[list[str]] = [header]
    for row in report.rows:
        rows.append(
            [row.account_code or "", row.account_name, row.root_type]
            + [_fmt(value) for value in row.amounts]
        )
    rows.append(["", "Total assets", "Asset"] + [_fmt(value) for value in report.total_assets])
    rows.append(
        ["", "Total liabilities", "Liability"] + [_fmt(value) for value in report.total_liabilities]
    )
    rows.append(["", "Total equity", "Equity"] + [_fmt(value) for value in report.total_equity])
    rows.append(["", "Difference", "Check"] + [_fmt(value) for value in report.difference])
    return _csv_response(rows, "balance-sheet.csv")
