"""Accounting API routes: trial balance, balances and period closing (issue #59).

``router`` holds the module's custom endpoints; the API mounts it under
``/api/v1/m/accounting`` plus the stable ``api_prefix``
(``/api/v1/accounting``) with the router-level auth, tenant, rate-limit
and enablement guard, so the routes below only declare their own grants
(``ARCHITECTURE.md`` §9.11, §10.6).

``GET /trial_balance`` and ``GET /balance`` answer from posted entries
through the ``accounting.posting`` service — other modules call the same
service, so the routes and the consumers can never disagree. Closing and
reopening are permissioned at the route (Accounts Manager closes; the
standard audit trail logs who did it and when).
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Annotated
from uuid import UUID

from erp_api.registries import EngineRegistries, get_engine_registries
from erp_api.resource.compiled import EngineHandle
from erp_api.resource.read import read_document
from erp_core.deps import CurrentContext, TransactionContext
from erp_core.permissions import require_permission
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from erp_accounting import service as gl_service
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
        from erp_core import errors as core_errors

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
