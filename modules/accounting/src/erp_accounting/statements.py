"""Financial statements over the general ledger (issue #62, §18).

Trial balance, profit and loss and balance sheet are pure reads of
``accounting.gl_entry``: one aggregation query per statement for every
requested period, plus one chart read. Nothing here trusts the
``account_balance`` cache — a statement dated in the past must report
the books as they stood then, and a cached balance only ever reflects
the present.

Sign conventions (``apps/docs/public/authoring/accounting.md``):

- The ledger stores base-currency ``debit`` and ``credit`` legs; a
  posted voucher always balances, so the sum of ``debit - credit`` over
  every account is zero.
- Trial balance presents opening, period movement and closing balances
  per account as debit/credit columns. Opening and closing are the
  signed cumulative balance split into its debit (positive) and credit
  (negative) side.
- Profit and loss presents income as ``credit - debit`` and expense as
  ``debit - credit``, so both are positive in normal use; the net result
  is income minus expense (negative is a loss).
- The balance sheet presents assets as ``debit - credit`` and
  liabilities/equity as ``credit - debit``, adds the unclosed
  income/expense balance as *current year earnings*, and reports whether
  assets equal liabilities plus equity.

Group accounts subtotal their whole subtree at any depth; only leaf
accounts hold postings. Amounts stay :class:`~decimal.Decimal` and are
quantized to the ledger base scale (two places) at the boundary.
"""

from __future__ import annotations

import calendar
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Final, Literal
from uuid import UUID

import asyncpg
from erp_core import errors
from erp_core.store import EntityStore

from erp_accounting import rules

__all__ = [
    "MAX_STATEMENT_PERIODS",
    "BalanceSheetLine",
    "BalanceSheetReport",
    "DrillDownEntry",
    "DrillDownPage",
    "ProfitAndLossLine",
    "ProfitAndLossReport",
    "StatementKind",
    "StatementPeriod",
    "StatementPeriodLike",
    "TrialBalanceLine",
    "TrialBalanceReport",
    "balance_sheet",
    "drill_down",
    "normalize_periods",
    "profit_and_loss",
    "resolve_periods",
    "trial_balance",
]

#: At most this many periods/columns per statement request. Twelve keeps a
#: comparison (this year vs last year, by month) in one query while the
#: conditional aggregation stays a bounded parameter list.
MAX_STATEMENT_PERIODS: Final = 12

#: The ledger's fixed base scale: statements serialize money with exactly
#: two decimals whatever the currency's own places are (``rules.BASE_PLACES``).
BASE_QUANTUM: Final = Decimal(1).scaleb(-rules.BASE_PLACES)

#: Comparison presets accepted by :func:`resolve_periods`.
COMPARE_MODES: Final = frozenset({"previous_period", "previous_year"})

StatementKind = Literal["trial_balance", "profit_loss", "balance_sheet"]

_PROFIT_AND_LOSS_ROOTS: Final = frozenset({"Income", "Expense"})
_BALANCE_SHEET_ROOTS: Final = frozenset({"Asset", "Liability", "Equity"})

#: Internal lower bound for "everything up to as_of"; the ledger predates it.
_EARLIEST: Final = date(1900, 1, 1)


def _dec(value: object) -> Decimal:
    """Coerce a database sum to Decimal exactly (no float round-trip)."""
    return Decimal(str(value))


def _money(value: Decimal) -> Decimal:
    """Quantize a base amount to the ledger's two decimal places."""
    return value.quantize(BASE_QUANTUM, rounding=ROUND_HALF_UP)


@dataclass(frozen=True, slots=True)
class StatementPeriod:
    """One statement column: a range (trial balance, P&L) or an as-of date.

    ``start_date`` is ``None`` for the balance sheet, whose column is the
    cumulative position at ``end_date``.
    """

    label: str
    start_date: date | None
    end_date: date


#: A statement column as callers outside the module may pass it: the
#: dataclass above or a plain mapping with ``label``, ``start_date`` and
#: ``end_date`` (dates or ISO strings), so the service contract stays
#: import-free for modules without ``erp_accounting`` (``ARCHITECTURE.md``
#: §9.12).
StatementPeriodLike = StatementPeriod | Mapping[str, Any]


def _coerce_date(value: Any, *, field: str) -> date:
    """Accept a date or its ISO string; anything else is a 400."""
    if isinstance(value, date) and not isinstance(value, bool):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError as exc:
            raise errors.ValidationError(
                f"Invalid statement period: {field} must be YYYY-MM-DD",
                field_errors=[{"field": field, "message": "must be YYYY-MM-DD"}],
            ) from exc
    raise errors.ValidationError(
        f"Invalid statement period: {field} must be a date or YYYY-MM-DD",
        field_errors=[{"field": field, "message": "must be a date or YYYY-MM-DD"}],
    )


def normalize_periods(raw: Sequence[StatementPeriodLike]) -> tuple[StatementPeriod, ...]:
    """Normalize caller periods to :class:`StatementPeriod` (import-free).

    The service accepts plain mappings so a module without accounting can
    call it through ``ctx.services``; dataclass instances pass through.
    ``start_date=None`` is the balance sheet's as-of column.
    """
    if len(raw) > MAX_STATEMENT_PERIODS:
        raise errors.ValidationError(
            f"A statement shows at most {MAX_STATEMENT_PERIODS} periods",
            field_errors=[
                {"field": "periods", "message": f"at most {MAX_STATEMENT_PERIODS} periods"}
            ],
        )
    periods: list[StatementPeriod] = []
    for index, item in enumerate(raw):
        if isinstance(item, StatementPeriod):
            periods.append(item)
            continue
        if "end_date" not in item:
            raise errors.ValidationError(
                f"Invalid statement period {index}: end_date is required",
                field_errors=[{"field": f"periods[{index}].end_date", "message": "required"}],
            )
        end = _coerce_date(item["end_date"], field=f"periods[{index}].end_date")
        start_raw = item.get("start_date")
        start = (
            None
            if start_raw is None
            else _coerce_date(start_raw, field=f"periods[{index}].start_date")
        )
        if start is not None and start > end:
            raise errors.ValidationError(
                f"Invalid statement period {index}: the range ends before it starts",
                field_errors=[
                    {
                        "field": f"periods[{index}].start_date",
                        "message": "must be on or before end_date",
                    }
                ],
            )
        label = item.get("label")
        periods.append(
            StatementPeriod(
                label=str(label) if label is not None else _period_label(start, end),
                start_date=start,
                end_date=end,
            )
        )
    return tuple(periods)


@dataclass(frozen=True, slots=True)
class _Account:
    """One chart node, loaded once per statement."""

    id: UUID
    code: str
    name: str
    root_type: str
    account_type: str
    parent: UUID | None
    is_group: bool


@dataclass(frozen=True, slots=True)
class TrialBalanceLine:
    """One trial-balance row with opening/movement/closing columns.

    Every tuple has one item per requested period; the opening and closing
    debit/credit pairs are the signed cumulative balance split into its two
    sides, while the movement pair is the raw debit/credit sums inside the
    period.
    """

    account: UUID
    account_code: str
    account_name: str
    root_type: str
    account_type: str
    parent_account: UUID | None
    is_group: bool
    depth: int
    opening_debit: tuple[Decimal, ...]
    opening_credit: tuple[Decimal, ...]
    period_debit: tuple[Decimal, ...]
    period_credit: tuple[Decimal, ...]
    closing_debit: tuple[Decimal, ...]
    closing_credit: tuple[Decimal, ...]

    def closing_net(self) -> tuple[Decimal, ...]:
        """Signed closing balance per column (debit positive)."""
        return tuple(
            dr - cr for dr, cr in zip(self.closing_debit, self.closing_credit, strict=True)
        )


@dataclass(frozen=True, slots=True)
class TrialBalanceReport:
    """Trial balance for one or more periods, reconciled column by column."""

    periods: tuple[StatementPeriod, ...]
    rows: tuple[TrialBalanceLine, ...]
    total_opening_debit: tuple[Decimal, ...]
    total_opening_credit: tuple[Decimal, ...]
    total_period_debit: tuple[Decimal, ...]
    total_period_credit: tuple[Decimal, ...]
    total_closing_debit: tuple[Decimal, ...]
    total_closing_credit: tuple[Decimal, ...]


@dataclass(frozen=True, slots=True)
class ProfitAndLossLine:
    """One P&L row; ``amounts`` are normal-side (positive) per period."""

    account: UUID
    account_code: str
    account_name: str
    root_type: str
    account_type: str
    parent_account: UUID | None
    is_group: bool
    depth: int
    amounts: tuple[Decimal, ...]


@dataclass(frozen=True, slots=True)
class ProfitAndLossReport:
    """Profit and loss per period with income, expense and net totals."""

    periods: tuple[StatementPeriod, ...]
    rows: tuple[ProfitAndLossLine, ...]
    income_total: tuple[Decimal, ...]
    expense_total: tuple[Decimal, ...]
    net_profit: tuple[Decimal, ...]


@dataclass(frozen=True, slots=True)
class BalanceSheetLine:
    """One balance-sheet row; ``amounts`` are normal-side per as-of date."""

    account: UUID | None
    account_code: str | None
    account_name: str
    root_type: str
    account_type: str
    parent_account: UUID | None
    is_group: bool
    depth: int
    amounts: tuple[Decimal, ...]
    synthetic: str | None = None


@dataclass(frozen=True, slots=True)
class BalanceSheetReport:
    """Balance sheet per as-of date with the accounting equation check."""

    periods: tuple[StatementPeriod, ...]
    rows: tuple[BalanceSheetLine, ...]
    total_assets: tuple[Decimal, ...]
    total_liabilities: tuple[Decimal, ...]
    total_equity: tuple[Decimal, ...]
    current_earnings: tuple[Decimal, ...]
    prior_unclosed_earnings: tuple[Decimal, ...]
    difference: tuple[Decimal, ...]
    balanced: tuple[bool, ...]


@dataclass(frozen=True, slots=True)
class DrillDownEntry:
    """One ledger row behind a statement line, with its voucher link."""

    id: UUID
    posting_date: date
    account: UUID
    account_code: str
    account_name: str
    root_type: str
    debit: Decimal
    credit: Decimal
    transaction_currency: str | None
    transaction_amount: Decimal | None
    exchange_rate: Decimal | None
    party_type: str | None
    party: str | None
    remarks: str | None
    is_reversal: bool
    source_entity: str | None
    source_id: UUID | None
    voucher_name: str | None


@dataclass(frozen=True, slots=True)
class DrillDownPage:
    """One page of ledger entries behind a statement line, with totals."""

    account: UUID
    account_code: str
    account_name: str
    root_type: str
    is_group: bool
    from_date: date | None
    to_date: date | None
    total: int
    offset: int
    limit: int
    total_debit: Decimal
    total_credit: Decimal
    net: Decimal
    statement_amount: Decimal
    exclude_closing: bool
    entries: tuple[DrillDownEntry, ...]


def _period_label(start: date | None, end: date) -> str:
    """Stable English label for a generated column (data, not UI copy)."""
    if start is None:
        return f"As of {end.isoformat()}"
    if start == end:
        return start.isoformat()
    return f"{start.isoformat()} - {end.isoformat()}"


def _shift_year(day: date, years: int) -> date:
    """Shift a date by whole years, clamping 29 February to the 28th."""
    try:
        return day.replace(year=day.year + years)
    except ValueError:
        return day.replace(year=day.year + years, day=28)


def _previous_month_end(day: date) -> date:
    """Last day of the calendar month before ``day``'s month."""
    first = day.replace(day=1)
    return first - timedelta(days=1)


def _is_whole_month(start: date, end: date) -> bool:
    """Whether a range is exactly one calendar month."""
    return (
        start.day == 1
        and start.year == end.year
        and start.month == end.month
        and end.day == calendar.monthrange(end.year, end.month)[1]
    )


def _previous_range(start: date, end: date) -> tuple[date, date]:
    """The comparison range immediately before a period.

    Whole calendar months compare with the previous calendar month
    (month versus previous month); every other range keeps its length
    and ends the day before the current start.
    """
    if _is_whole_month(start, end):
        previous_end = start - timedelta(days=1)
        return previous_end.replace(day=1), previous_end
    length = (end - start).days + 1
    previous_end = start - timedelta(days=1)
    return previous_end - timedelta(days=length - 1), previous_end


def _parse_range(value: str, *, index: int) -> StatementPeriod:
    """Parse one ``from:to`` custom period, refusing malformed values."""
    field = f"periods[{index}]"
    if value.count(":") != 1:
        raise errors.ValidationError(
            f"Invalid statement period {value!r}: expected from:to",
            field_errors=[{"field": field, "message": "expected from:to"}],
        )
    raw_start, raw_end = value.split(":", 1)
    try:
        start = date.fromisoformat(raw_start)
        end = date.fromisoformat(raw_end)
    except ValueError as exc:
        raise errors.ValidationError(
            f"Invalid statement period {value!r}: dates must be YYYY-MM-DD",
            field_errors=[{"field": field, "message": "dates must be YYYY-MM-DD"}],
        ) from exc
    if start > end:
        raise errors.ValidationError(
            f"Invalid statement period {value!r}: the range ends before it starts",
            field_errors=[{"field": field, "message": "from must be on or before to"}],
        )
    return StatementPeriod(label=_period_label(start, end), start_date=start, end_date=end)


def _parse_as_of(value: str, *, index: int) -> StatementPeriod:
    """Parse one custom as-of date for the balance sheet."""
    field = f"periods[{index}]"
    try:
        day = date.fromisoformat(value)
    except ValueError as exc:
        raise errors.ValidationError(
            f"Invalid statement period {value!r}: expected a YYYY-MM-DD date",
            field_errors=[{"field": field, "message": "expected a YYYY-MM-DD date"}],
        ) from exc
    return StatementPeriod(label=_period_label(None, day), start_date=None, end_date=day)


def _with_previous(period: StatementPeriod, kind: StatementKind, compare: str) -> StatementPeriod:
    """One comparison column immediately before the base column."""
    if period.start_date is None and kind != "balance_sheet":
        raise errors.ValidationError(
            "A comparison needs a period with a start date",
            field_errors=[{"field": "compare", "message": "period has no start date"}],
        )
    if compare == "previous_year":
        return StatementPeriod(
            label=_period_label(
                _shift_year(period.start_date, -1) if period.start_date else None,
                _shift_year(period.end_date, -1),
            ),
            start_date=_shift_year(period.start_date, -1) if period.start_date else None,
            end_date=_shift_year(period.end_date, -1),
        )
    if kind == "balance_sheet":
        previous = _previous_month_end(period.end_date)
        return StatementPeriod(
            label=_period_label(None, previous), start_date=None, end_date=previous
        )
    start = period.start_date
    if start is None:  # pragma: no cover - guarded above
        raise errors.ValidationError(
            "A comparison needs a period with a start date",
            field_errors=[{"field": "compare", "message": "period has no start date"}],
        )
    previous_start, previous_end = _previous_range(start, period.end_date)
    return StatementPeriod(
        label=_period_label(previous_start, previous_end),
        start_date=previous_start,
        end_date=previous_end,
    )


async def _fiscal_year_period(
    connection: asyncpg.Connection, *, tenant_id: UUID, fiscal_year_id: UUID
) -> tuple[str, date, date]:
    """Load one tenant's fiscal year dates, or 404 without leaking existence."""
    row = await connection.fetchrow(
        "SELECT year_name, start_date, end_date FROM accounting.fiscal_year"
        " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
        fiscal_year_id,
        tenant_id,
    )
    if row is None:
        raise errors.NotFound(f"Unknown accounting.FiscalYear {fiscal_year_id} in this tenant")
    return str(row["year_name"]), row["start_date"], row["end_date"]


async def _fiscal_period_period(
    connection: asyncpg.Connection, *, tenant_id: UUID, fiscal_period_id: UUID
) -> tuple[str, date, date]:
    """Load one tenant's fiscal period dates, or 404 without leaking existence."""
    row = await connection.fetchrow(
        "SELECT period_name, start_date, end_date FROM accounting.fiscal_period"
        " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
        fiscal_period_id,
        tenant_id,
    )
    if row is None:
        raise errors.NotFound(f"Unknown accounting.FiscalPeriod {fiscal_period_id} in this tenant")
    return str(row["period_name"]), row["start_date"], row["end_date"]


async def resolve_periods(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    kind: StatementKind,
    fiscal_year_id: UUID | None = None,
    fiscal_period_id: UUID | None = None,
    from_date: date | None = None,
    to_date: date | None = None,
    as_of: date | None = None,
    compare: str | None = None,
    custom_periods: Sequence[str] | None = None,
) -> tuple[StatementPeriod, ...]:
    """Resolve the requested statement periods into one column per period.

    Exactly one selection is accepted: a fiscal year, a fiscal period,
    an explicit ``from_date``/``to_date`` pair, an ``as_of`` date, or a
    list of custom periods (``from:to`` for ranges, a single date for the
    balance sheet). With no selection the current calendar year to date
    is used (today for the balance sheet). ``compare`` adds one previous
    column; custom period lists cannot be combined with it.
    """
    selected = [
        fiscal_year_id is not None,
        fiscal_period_id is not None,
        from_date is not None or to_date is not None,
        as_of is not None and kind != "profit_loss",
        bool(custom_periods),
    ]
    if sum(selected) > 1:
        raise errors.ValidationError(
            "Choose one statement period: fiscal_year, fiscal_period,"
            " from_date/to_date, as_of, or periods",
            field_errors=[
                {
                    "field": "period",
                    "message": "only one period selection may be given",
                }
            ],
        )
    if compare is not None and compare not in COMPARE_MODES:
        raise errors.ValidationError(
            f"Invalid comparison {compare!r}: expected previous_period or previous_year",
            field_errors=[
                {"field": "compare", "message": "must be previous_period or previous_year"}
            ],
        )
    if custom_periods and compare is not None:
        raise errors.ValidationError(
            "Custom periods cannot be combined with a comparison preset",
            field_errors=[{"field": "periods", "message": "remove compare when listing periods"}],
        )
    if kind == "balance_sheet" and (from_date is not None or to_date is not None):
        raise errors.ValidationError(
            "The balance sheet takes an as-of date, not a range",
            field_errors=[{"field": "as_of", "message": "use as_of instead of from_date/to_date"}],
        )
    if kind == "profit_loss" and as_of is not None:
        raise errors.ValidationError(
            "The profit and loss statement takes a period, not an as-of date",
            field_errors=[{"field": "as_of", "message": "use from_date and to_date"}],
        )

    periods: list[StatementPeriod] = []
    if custom_periods:
        for index, value in enumerate(custom_periods):
            if kind == "balance_sheet":
                periods.append(_parse_as_of(value, index=index))
            else:
                periods.append(_parse_range(value, index=index))
    elif fiscal_year_id is not None or fiscal_period_id is not None:
        if fiscal_year_id is not None:
            name, start, end = await _fiscal_year_period(
                connection, tenant_id=tenant_id, fiscal_year_id=fiscal_year_id
            )
        else:
            if fiscal_period_id is None:  # pragma: no cover - guarded above
                raise errors.ValidationError(
                    "A fiscal period is required", field_errors=[{"field": "fiscal_period"}]
                )
            name, start, end = await _fiscal_period_period(
                connection, tenant_id=tenant_id, fiscal_period_id=fiscal_period_id
            )
        periods.append(
            StatementPeriod(
                label=name if kind != "balance_sheet" else _period_label(None, end),
                start_date=None if kind == "balance_sheet" else start,
                end_date=end,
            )
        )
    elif from_date is not None or to_date is not None:
        if from_date is None or to_date is None:
            raise errors.ValidationError(
                "A custom statement period needs both from_date and to_date",
                field_errors=[
                    {"field": "from_date", "message": "from_date and to_date go together"}
                ],
            )
        if from_date > to_date:
            raise errors.ValidationError(
                "Invalid statement period: from_date is after to_date",
                field_errors=[{"field": "from_date", "message": "must be on or before to_date"}],
            )
        periods.append(
            StatementPeriod(
                label=_period_label(from_date, to_date), start_date=from_date, end_date=to_date
            )
        )
    elif as_of is not None:
        periods.append(
            StatementPeriod(
                label=_period_label(None, as_of),
                start_date=None if kind == "balance_sheet" else _EARLIEST,
                end_date=as_of,
            )
        )
    elif kind == "balance_sheet":
        periods.append(
            StatementPeriod(
                label=_period_label(None, date.today()), start_date=None, end_date=date.today()
            )
        )
    else:
        today = date.today()
        periods.append(
            StatementPeriod(
                label=_period_label(date(today.year, 1, 1), today),
                start_date=date(today.year, 1, 1),
                end_date=today,
            )
        )

    if len(periods) > MAX_STATEMENT_PERIODS:
        raise errors.ValidationError(
            f"A statement shows at most {MAX_STATEMENT_PERIODS} periods",
            field_errors=[
                {"field": "periods", "message": f"at most {MAX_STATEMENT_PERIODS} periods"}
            ],
        )
    if compare is not None:
        try:
            previous = _with_previous(periods[0], kind, compare)
        except (OverflowError, ValueError) as exc:
            raise errors.ValidationError(
                "The comparison period falls outside the supported date range",
                field_errors=[
                    {"field": "compare", "message": "no comparable period before this one"}
                ],
            ) from exc
        periods.insert(0, previous)
    return tuple(periods)


async def _load_accounts(
    connection: asyncpg.Connection, *, tenant_id: UUID
) -> dict[UUID, _Account]:
    """Every live chart account of one tenant, keyed by id (one query)."""
    rows = await connection.fetch(
        "SELECT id, account_code, account_name, root_type, account_type,"
        " parent_account, is_group"
        " FROM accounting.account"
        " WHERE tenant_id = $1 AND deleted_at IS NULL"
        " ORDER BY account_code",
        tenant_id,
    )
    accounts: dict[UUID, _Account] = {}
    for row in rows:
        accounts[row["id"]] = _Account(
            id=row["id"],
            code=str(row["account_code"]),
            name=str(row["account_name"]),
            root_type=str(row["root_type"]),
            account_type=str(row["account_type"]),
            parent=row["parent_account"],
            is_group=bool(row["is_group"]),
        )
    return accounts


async def _movement_sums(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    periods: Sequence[StatementPeriod],
) -> dict[UUID, list[tuple[Decimal, Decimal, Decimal, Decimal, Decimal, Decimal]]]:
    """Per-account opening and in-period debit/credit sums, in one query.

    Returns ``{account: [(opening_debit, opening_credit, period_debit,
    period_credit, operating_debit, operating_credit), ...]}`` with one
    tuple per period. Opening sums every entry before the period start;
    the period sums entries inside it. ``operating_*`` are the same
    in-period sums without year-end closing journals, which are balanced
    bookkeeping entries rather than operating activity (issue #62 review):
    profit and loss and the trial-balance movement columns use them, while
    the balance sheet and the trial-balance closing balances use the full
    period sums.

    Cancelling a closing journal appends reversal rows with the same
    ``source_id``, so the closing-journal link excludes both the closing
    entry and its reversal — a reopened year reads like an open one.
    """
    parts: list[str] = []
    params: list[object] = [tenant_id]
    for index, period in enumerate(periods):
        start = period.start_date if period.start_date is not None else _EARLIEST
        params.append(start)
        start_index = len(params)
        params.append(period.end_date)
        end_index = len(params)
        parts.append(
            f"COALESCE(SUM(CASE WHEN e.posting_date < ${start_index}"
            f" THEN e.debit ELSE 0 END), 0) AS opening_debit_{index}"
        )
        parts.append(
            f"COALESCE(SUM(CASE WHEN e.posting_date < ${start_index}"
            f" THEN e.credit ELSE 0 END), 0) AS opening_credit_{index}"
        )
        parts.append(
            f"COALESCE(SUM(CASE WHEN e.posting_date BETWEEN ${start_index}"
            f" AND ${end_index} THEN e.debit ELSE 0 END), 0) AS period_debit_{index}"
        )
        parts.append(
            f"COALESCE(SUM(CASE WHEN e.posting_date BETWEEN ${start_index}"
            f" AND ${end_index} THEN e.credit ELSE 0 END), 0) AS period_credit_{index}"
        )
        parts.append(
            f"COALESCE(SUM(CASE WHEN e.posting_date BETWEEN ${start_index}"
            f" AND ${end_index} AND NOT COALESCE(j.is_closing_entry, false)"
            f" THEN e.debit ELSE 0 END), 0) AS operating_debit_{index}"
        )
        parts.append(
            f"COALESCE(SUM(CASE WHEN e.posting_date BETWEEN ${start_index}"
            f" AND ${end_index} AND NOT COALESCE(j.is_closing_entry, false)"
            f" THEN e.credit ELSE 0 END), 0) AS operating_credit_{index}"
        )
    params.append(max(period.end_date for period in periods))
    cap_index = len(params)
    rows = await connection.fetch(
        "SELECT e.account, " + ", ".join(parts) + " FROM accounting.gl_entry e"
        " LEFT JOIN accounting.journal_entry j ON j.id = e.source_id"
        " AND j.tenant_id = e.tenant_id"
        " AND e.source_entity = 'accounting.JournalEntry'"
        " WHERE e.tenant_id = $1 AND e.deleted_at IS NULL"
        f" AND e.posting_date <= ${cap_index}"
        " GROUP BY e.account",
        *params,
    )
    sums: dict[UUID, list[tuple[Decimal, Decimal, Decimal, Decimal, Decimal, Decimal]]] = {}
    for row in rows:
        cells: list[tuple[Decimal, Decimal, Decimal, Decimal, Decimal, Decimal]] = []
        for index in range(len(periods)):
            cells.append(
                (
                    _dec(row[f"opening_debit_{index}"]),
                    _dec(row[f"opening_credit_{index}"]),
                    _dec(row[f"period_debit_{index}"]),
                    _dec(row[f"period_credit_{index}"]),
                    _dec(row[f"operating_debit_{index}"]),
                    _dec(row[f"operating_credit_{index}"]),
                )
            )
        sums[row["account"]] = cells
    return sums


def _tree(
    accounts: dict[UUID, _Account], included: Iterable[UUID]
) -> tuple[dict[UUID, list[UUID]], list[UUID]]:
    """Children adjacency and sorted roots for the included chart nodes."""
    wanted = set(included)
    children: dict[UUID, list[UUID]] = defaultdict(list)
    roots: list[UUID] = []
    for account_id in wanted:
        account = accounts[account_id]
        parent = account.parent
        if parent is not None and parent in wanted and parent != account_id:
            children[parent].append(account_id)
        else:
            roots.append(account_id)
    for node_children in children.values():
        node_children.sort(key=lambda account_id: accounts[account_id].code)
    roots.sort(key=lambda account_id: accounts[account_id].code)
    return dict(children), roots


def _rollup(
    own: dict[UUID, list[Decimal]],
    children: dict[UUID, list[UUID]],
    roots: Iterable[UUID],
    *,
    width: int,
) -> dict[UUID, list[Decimal]]:
    """Bottom-up subtree totals for every included account."""
    totals: dict[UUID, list[Decimal]] = {}
    visiting: set[UUID] = set()

    def visit(node: UUID) -> list[Decimal]:
        cached = totals.get(node)
        if cached is not None:
            return cached
        if node in visiting:  # pragma: no cover - the kernel's tree rule forbids cycles
            return [Decimal(0)] * width
        visiting.add(node)
        values = list(own.get(node, [Decimal(0)] * width))
        for child in children.get(node, []):
            child_values = visit(child)
            values = [left + right for left, right in zip(values, child_values, strict=True)]
        visiting.discard(node)
        totals[node] = values
        return values

    for root in roots:
        visit(root)
    return totals


def _walk(roots: Iterable[UUID], children: dict[UUID, list[UUID]]) -> Iterable[tuple[UUID, int]]:
    """Depth-first traversal yielding ``(account, depth)`` in display order."""
    stack: list[tuple[UUID, int]] = [(root, 0) for root in reversed(list(roots))]
    while stack:
        node, depth = stack.pop()
        yield node, depth
        for child in reversed(children.get(node, [])):
            stack.append((child, depth + 1))


def _ancestors(
    account_id: UUID, accounts: dict[UUID, _Account], allowed: frozenset[str] | None
) -> list[UUID]:
    """The account and its ancestors that belong to the statement's roots."""
    chain: list[UUID] = []
    seen: set[UUID] = set()
    current: UUID | None = account_id
    while current is not None and current in accounts and current not in seen:
        seen.add(current)
        account = accounts[current]
        if allowed is not None and account.root_type not in allowed:
            break
        chain.append(current)
        current = account.parent
    return chain


async def trial_balance(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    periods: Sequence[StatementPeriodLike],
) -> TrialBalanceReport:
    """Trial balance with opening, movement and closing columns per period.

    One chart query plus one aggregation query; group rows subtotal their
    subtree. Totals are taken from the report's tree leaves, so every
    column stays reconciled whatever the chart's shape is.
    """
    if not periods:
        raise errors.ValidationError(
            "A trial balance needs at least one period",
            field_errors=[{"field": "periods", "message": "at least one period"}],
        )
    periods = normalize_periods(periods)
    accounts = await _load_accounts(connection, tenant_id=tenant_id)
    sums = await _movement_sums(connection, tenant_id=tenant_id, periods=periods)
    own: dict[UUID, list[Decimal]] = {}
    for account_id, cells in sums.items():
        if account_id not in accounts:
            continue
        values: list[Decimal] = []
        for (
            open_debit,
            open_credit,
            moved_debit,
            moved_credit,
            operating_debit,
            operating_credit,
        ) in cells:
            opening_net = open_debit - open_credit
            values.extend(
                [
                    opening_net,
                    operating_debit,
                    operating_credit,
                    opening_net + moved_debit - moved_credit,
                ]
            )
        if any(value != 0 for value in values):
            own[account_id] = values
    included: set[UUID] = set(own)
    for account_id in list(own):
        included.update(_ancestors(account_id, accounts, None))
    children, roots = _tree(accounts, included)
    width = len(periods) * 4
    totals = _rollup(own, children, roots, width=width)

    lines: list[TrialBalanceLine] = []
    for account_id, depth in _walk(roots, children):
        account = accounts[account_id]
        values = totals[account_id]
        opening_debit = tuple(
            _money(max(values[index * 4], Decimal(0))) for index in range(len(periods))
        )
        opening_credit = tuple(
            _money(max(-values[index * 4], Decimal(0))) for index in range(len(periods))
        )
        period_debit = tuple(_money(values[index * 4 + 1]) for index in range(len(periods)))
        period_credit = tuple(_money(values[index * 4 + 2]) for index in range(len(periods)))
        closing_debit = tuple(
            _money(max(values[index * 4 + 3], Decimal(0))) for index in range(len(periods))
        )
        closing_credit = tuple(
            _money(max(-values[index * 4 + 3], Decimal(0))) for index in range(len(periods))
        )
        lines.append(
            TrialBalanceLine(
                account=account.id,
                account_code=account.code,
                account_name=account.name,
                root_type=account.root_type,
                account_type=account.account_type,
                parent_account=account.parent,
                is_group=account.is_group,
                depth=depth,
                opening_debit=opening_debit,
                opening_credit=opening_credit,
                period_debit=period_debit,
                period_credit=period_credit,
                closing_debit=closing_debit,
                closing_credit=closing_credit,
            )
        )

    leaves = [node for node in included if not children.get(node)]
    total_opening_debit = [Decimal(0)] * len(periods)
    total_opening_credit = [Decimal(0)] * len(periods)
    total_period_debit = [Decimal(0)] * len(periods)
    total_period_credit = [Decimal(0)] * len(periods)
    total_closing_debit = [Decimal(0)] * len(periods)
    total_closing_credit = [Decimal(0)] * len(periods)
    for node in leaves:
        values = totals[node]
        for index in range(len(periods)):
            opening_net = values[index * 4]
            closing_net = values[index * 4 + 3]
            total_opening_debit[index] += max(opening_net, Decimal(0))
            total_opening_credit[index] += max(-opening_net, Decimal(0))
            total_period_debit[index] += values[index * 4 + 1]
            total_period_credit[index] += values[index * 4 + 2]
            total_closing_debit[index] += max(closing_net, Decimal(0))
            total_closing_credit[index] += max(-closing_net, Decimal(0))
    return TrialBalanceReport(
        periods=tuple(periods),
        rows=tuple(lines),
        total_opening_debit=tuple(_money(value) for value in total_opening_debit),
        total_opening_credit=tuple(_money(value) for value in total_opening_credit),
        total_period_debit=tuple(_money(value) for value in total_period_debit),
        total_period_credit=tuple(_money(value) for value in total_period_credit),
        total_closing_debit=tuple(_money(value) for value in total_closing_debit),
        total_closing_credit=tuple(_money(value) for value in total_closing_credit),
    )


async def profit_and_loss(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    periods: Sequence[StatementPeriodLike],
) -> ProfitAndLossReport:
    """Income and expense over one or more periods, grouped by the chart.

    Income rows are presented as ``credit - debit`` and expense rows as
    ``debit - credit``; group rows subtotal their children. Totals are
    taken from each section's roots, so an account that only moved in one
    period still appears (with a zero in the other columns).
    """
    if not periods:
        raise errors.ValidationError(
            "A profit and loss statement needs at least one period",
            field_errors=[{"field": "periods", "message": "at least one period"}],
        )
    periods = normalize_periods(periods)
    accounts = await _load_accounts(connection, tenant_id=tenant_id)
    sums = await _movement_sums(connection, tenant_id=tenant_id, periods=periods)
    pl_accounts = {
        account_id: account
        for account_id, account in accounts.items()
        if account.root_type in _PROFIT_AND_LOSS_ROOTS
    }
    own: dict[UUID, list[Decimal]] = {}
    for account_id, account in pl_accounts.items():
        cells = sums.get(account_id)
        if cells is None:
            continue
        values: list[Decimal] = []
        for (
            _opening_debit,
            _opening_credit,
            _period_debit,
            _period_credit,
            operating_debit,
            operating_credit,
        ) in cells:
            if account.root_type == "Income":
                values.append(operating_credit - operating_debit)
            else:
                values.append(operating_debit - operating_credit)
        if any(value != 0 for value in values):
            own[account_id] = values
    included: set[UUID] = set(own)
    for account_id in list(own):
        included.update(_ancestors(account_id, accounts, _PROFIT_AND_LOSS_ROOTS))
    children, roots = _tree(accounts, included)
    totals = _rollup(own, children, roots, width=len(periods))

    lines: list[ProfitAndLossLine] = []
    for account_id, depth in _walk(roots, children):
        account = accounts[account_id]
        lines.append(
            ProfitAndLossLine(
                account=account.id,
                account_code=account.code,
                account_name=account.name,
                root_type=account.root_type,
                account_type=account.account_type,
                parent_account=account.parent,
                is_group=account.is_group,
                depth=depth,
                amounts=tuple(_money(value) for value in totals[account_id]),
            )
        )
    income = [Decimal(0)] * len(periods)
    expense = [Decimal(0)] * len(periods)
    # Totals come from the leaf amounts by root type, not from the tree
    # roots: a chart that oddly nests one root type under another still
    # reports income and expense in their own sections.
    for account_id, values in own.items():
        target = income if accounts[account_id].root_type == "Income" else expense
        for index in range(len(periods)):
            target[index] += values[index]
    return ProfitAndLossReport(
        periods=tuple(periods),
        rows=tuple(lines),
        income_total=tuple(_money(value) for value in income),
        expense_total=tuple(_money(value) for value in expense),
        net_profit=tuple(_money(left - right) for left, right in zip(income, expense, strict=True)),
    )


async def _fiscal_year_ranges(
    connection: asyncpg.Connection, *, tenant_id: UUID
) -> tuple[tuple[date, date], ...]:
    """Live fiscal year ranges of one tenant (newest first)."""
    rows = await connection.fetch(
        "SELECT start_date, end_date FROM accounting.fiscal_year"
        " WHERE tenant_id = $1 AND deleted_at IS NULL ORDER BY start_date DESC",
        tenant_id,
    )
    return tuple((row["start_date"], row["end_date"]) for row in rows)


def _current_year_start(as_of: date, ranges: Iterable[tuple[date, date]]) -> date:
    """First day of the fiscal year containing ``as_of`` (or the beginning).

    The balance sheet splits unclosed earnings into the current fiscal
    year and earlier unclosed years; without a covering fiscal year all
    unclosed earnings are current.
    """
    for start, end in ranges:
        if start <= as_of <= end:
            return start
    return _EARLIEST


async def balance_sheet(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    periods: Sequence[StatementPeriodLike],
) -> BalanceSheetReport:
    """Assets, liabilities and equity as of one or more dates.

    The unclosed income/expense balance is split into the current fiscal
    year's earnings and earlier unclosed years, so the sheet balances
    before a year close and reports the same totals after it (closing
    entries move the earnings into retained earnings without changing
    equity). Closing journals stay in the balance sheet: they are what
    zeroes the earnings accounts at the close.
    """
    if not periods:
        raise errors.ValidationError(
            "A balance sheet needs at least one as-of date",
            field_errors=[{"field": "periods", "message": "at least one as-of date"}],
        )
    periods = normalize_periods(periods)
    for period in periods:
        if period.start_date is not None:
            raise errors.ValidationError(
                "The balance sheet takes as-of dates, not ranges",
                field_errors=[{"field": "periods", "message": "expected as-of dates"}],
            )
    accounts = await _load_accounts(connection, tenant_id=tenant_id)
    ranges = await _fiscal_year_ranges(connection, tenant_id=tenant_id)
    internal_periods = tuple(
        StatementPeriod(
            label=period.label,
            start_date=_current_year_start(period.end_date, ranges),
            end_date=period.end_date,
        )
        for period in periods
    )
    sums = await _movement_sums(connection, tenant_id=tenant_id, periods=internal_periods)
    own: dict[UUID, list[Decimal]] = {}
    earnings = [Decimal(0)] * len(periods)
    prior_earnings = [Decimal(0)] * len(periods)
    for account_id, account in accounts.items():
        cells = sums.get(account_id)
        if cells is None:
            continue
        total_nets = [
            opening_debit - opening_credit + period_debit - period_credit
            for (
                opening_debit,
                opening_credit,
                period_debit,
                period_credit,
                _moved_debit,
                _moved_credit,
            ) in cells
        ]
        current_nets = [
            period_debit - period_credit
            for (
                _od,
                _oc,
                period_debit,
                period_credit,
                _moved_debit,
                _moved_credit,
            ) in cells
        ]
        prior_nets = [
            opening_debit - opening_credit
            for (
                opening_debit,
                opening_credit,
                _pd,
                _pc,
                _moved_debit,
                _moved_credit,
            ) in cells
        ]
        if account.root_type in _PROFIT_AND_LOSS_ROOTS:
            for index in range(len(periods)):
                earnings[index] -= current_nets[index]
                prior_earnings[index] -= prior_nets[index]
        elif account.root_type in _BALANCE_SHEET_ROOTS:
            values = total_nets if account.root_type == "Asset" else [-net for net in total_nets]
            if any(value != 0 for value in values):
                own[account_id] = values
    included: set[UUID] = set(own)
    for account_id in list(own):
        included.update(_ancestors(account_id, accounts, _BALANCE_SHEET_ROOTS))
    children, roots = _tree(accounts, included)
    totals = _rollup(own, children, roots, width=len(periods))

    lines: list[BalanceSheetLine] = []
    for account_id, depth in _walk(roots, children):
        account = accounts[account_id]
        lines.append(
            BalanceSheetLine(
                account=account.id,
                account_code=account.code,
                account_name=account.name,
                root_type=account.root_type,
                account_type=account.account_type,
                parent_account=account.parent,
                is_group=account.is_group,
                depth=depth,
                amounts=tuple(_money(value) for value in totals[account_id]),
            )
        )
    lines.append(
        BalanceSheetLine(
            account=None,
            account_code=None,
            account_name="Current year earnings",
            root_type="Equity",
            account_type="none",
            parent_account=None,
            is_group=False,
            depth=0,
            amounts=tuple(_money(value) for value in earnings),
            synthetic="current_earnings",
        )
    )
    if any(value != 0 for value in prior_earnings):
        lines.append(
            BalanceSheetLine(
                account=None,
                account_code=None,
                account_name="Retained earnings (unclosed)",
                root_type="Equity",
                account_type="none",
                parent_account=None,
                is_group=False,
                depth=0,
                amounts=tuple(_money(value) for value in prior_earnings),
                synthetic="prior_unclosed_earnings",
            )
        )
    assets = [Decimal(0)] * len(periods)
    liabilities = [Decimal(0)] * len(periods)
    equity = [Decimal(0)] * len(periods)
    # Totals use each account's own presentation amount by root type, so a
    # mixed-root chart cannot unbalance the sheet; group rows still show
    # their subtree as the chart defines it.
    for account_id, values in own.items():
        target = (
            assets
            if accounts[account_id].root_type == "Asset"
            else liabilities
            if accounts[account_id].root_type == "Liability"
            else equity
        )
        for index in range(len(periods)):
            target[index] += values[index]
    equity_with_earnings = [
        total + earning + prior
        for total, earning, prior in zip(equity, earnings, prior_earnings, strict=True)
    ]
    difference = [
        asset - liability - total_equity
        for asset, liability, total_equity in zip(
            assets, liabilities, equity_with_earnings, strict=True
        )
    ]
    return BalanceSheetReport(
        periods=tuple(periods),
        rows=tuple(lines),
        total_assets=tuple(_money(value) for value in assets),
        total_liabilities=tuple(_money(value) for value in liabilities),
        total_equity=tuple(_money(value) for value in equity_with_earnings),
        current_earnings=tuple(_money(value) for value in earnings),
        prior_unclosed_earnings=tuple(_money(value) for value in prior_earnings),
        difference=tuple(_money(value) for value in difference),
        balanced=tuple(value == 0 for value in difference),
    )


async def drill_down(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    account_id: UUID,
    from_date: date | None = None,
    to_date: date | None = None,
    limit: int = 50,
    offset: int = 0,
    exclude_closing: bool = False,
) -> DrillDownPage:
    """One page of ledger entries behind an account (its whole subtree).

    The totals cover the whole filtered set, not just the page, so a
    statement line can be checked against its drill-down exactly. Group
    accounts include every descendant account; a leaf includes itself.
    ``exclude_closing`` drops year-end closing journals (and their
    reversals) for profit-and-loss and trial-balance movement lines.
    """
    if limit < 1 or limit > 500:
        raise errors.ValidationError(
            "Invalid drill-down page size: limit must be between 1 and 500",
            field_errors=[{"field": "limit", "message": "between 1 and 500"}],
        )
    if offset < 0:
        raise errors.ValidationError(
            "Invalid drill-down offset: must be zero or more",
            field_errors=[{"field": "offset", "message": "must be zero or more"}],
        )
    if from_date is not None and to_date is not None and from_date > to_date:
        raise errors.ValidationError(
            "Invalid drill-down range: from_date is after to_date",
            field_errors=[{"field": "from_date", "message": "must be on or before to_date"}],
        )
    accounts = await _load_accounts(connection, tenant_id=tenant_id)
    account = accounts.get(account_id)
    if account is None:
        raise errors.NotFound(f"Unknown accounting.Account {account_id} in this tenant")

    clauses = ["e.deleted_at IS NULL"]
    params: list[object] = [tenant_id, account_id]
    if from_date is not None:
        params.append(from_date)
        clauses.append(f"e.posting_date >= ${len(params)}")
    if to_date is not None:
        params.append(to_date)
        clauses.append(f"e.posting_date <= ${len(params)}")
    if exclude_closing:
        clauses.append("NOT COALESCE(j.is_closing_entry, false)")
    where = " AND ".join(clauses)
    # The recursive subtree CTE is spelled out in each statement (not shared
    # through a variable) so the tenant predicates stay in one literal the
    # CI tenant-SQL guard can prove.
    summary = await connection.fetchrow(
        "WITH RECURSIVE subtree(id) AS ("
        " SELECT id FROM accounting.account"
        "  WHERE id = $2 AND tenant_id = $1 AND deleted_at IS NULL"
        " UNION ALL"
        " SELECT c.id FROM accounting.account c"
        "  JOIN subtree s ON c.parent_account = s.id"
        " WHERE c.tenant_id = $1 AND c.deleted_at IS NULL)"
        " SELECT COUNT(*) AS total, COALESCE(SUM(e.debit), 0) AS debit,"
        " COALESCE(SUM(e.credit), 0) AS credit"
        " FROM accounting.gl_entry e"
        " LEFT JOIN accounting.journal_entry j ON j.id = e.source_id"
        " AND j.tenant_id = e.tenant_id AND e.source_entity = 'accounting.JournalEntry'"
        f" WHERE e.tenant_id = $1 AND {where} AND e.account IN (SELECT id FROM subtree)",
        *params,
    )
    if summary is None:  # pragma: no cover - a COUNT row always comes back
        raise errors.IntegrationError("Drill-down summary query returned no row")
    page_params = [*params, limit, offset]
    rows = await connection.fetch(
        "WITH RECURSIVE subtree(id) AS ("
        " SELECT id FROM accounting.account"
        "  WHERE id = $2 AND tenant_id = $1 AND deleted_at IS NULL"
        " UNION ALL"
        " SELECT c.id FROM accounting.account c"
        "  JOIN subtree s ON c.parent_account = s.id"
        " WHERE c.tenant_id = $1 AND c.deleted_at IS NULL)"
        " SELECT e.id, e.posting_date, e.account, a.account_code, a.account_name,"
        " a.root_type, e.debit, e.credit, e.transaction_currency,"
        " e.transaction_amount, e.exchange_rate, e.party_type, e.party, e.remarks,"
        " e.is_reversal, e.source_entity, e.source_id, j.name AS voucher_name"
        " FROM accounting.gl_entry e"
        " JOIN accounting.account a ON a.id = e.account AND a.tenant_id = e.tenant_id"
        " LEFT JOIN accounting.journal_entry j ON j.id = e.source_id"
        " AND j.tenant_id = e.tenant_id AND e.source_entity = 'accounting.JournalEntry'"
        f" WHERE e.tenant_id = $1 AND {where} AND e.account IN (SELECT id FROM subtree)"
        " ORDER BY e.posting_date DESC, e.created_at DESC, e.id DESC"
        f" LIMIT ${len(page_params) - 1} OFFSET ${len(page_params)}",
        *page_params,
    )
    names: dict[tuple[str, UUID], str] = {}
    wanted: dict[str, set[UUID]] = defaultdict(set)
    for row in rows:
        entity = row["source_entity"]
        source_id = row["source_id"]
        if entity and source_id and entity != "accounting.JournalEntry":
            wanted[str(entity)].add(UUID(str(source_id)))
    for entity, ids in wanted.items():
        try:
            store = await EntityStore.for_entity(connection, entity, tenant_id=tenant_id)
            documents = await store.find_many(
                {"field": "id", "op": "in", "value": [str(item) for item in ids]},
                limit=len(ids),
            )
        except errors.NotFound:
            continue
        for document in documents:
            document_id = document.get("id")
            document_name = document.get("name")
            if document_id is not None and document_name is not None:
                names[(entity, UUID(str(document_id)))] = str(document_name)
    entries_list: list[DrillDownEntry] = []
    for row in rows:
        source_entity = str(row["source_entity"]) if row["source_entity"] else None
        source_id = UUID(str(row["source_id"])) if row["source_id"] else None
        voucher_name = str(row["voucher_name"]) if row["voucher_name"] else None
        if voucher_name is None and source_entity is not None and source_id is not None:
            voucher_name = names.get((source_entity, source_id))
        entries_list.append(
            DrillDownEntry(
                id=row["id"],
                posting_date=row["posting_date"],
                account=row["account"],
                account_code=str(row["account_code"]),
                account_name=str(row["account_name"]),
                root_type=str(row["root_type"]),
                debit=_money(_dec(row["debit"])),
                credit=_money(_dec(row["credit"])),
                transaction_currency=(
                    str(row["transaction_currency"]) if row["transaction_currency"] else None
                ),
                transaction_amount=(
                    _dec(row["transaction_amount"])
                    if row["transaction_amount"] is not None
                    else None
                ),
                exchange_rate=(
                    _dec(row["exchange_rate"]) if row["exchange_rate"] is not None else None
                ),
                party_type=str(row["party_type"]) if row["party_type"] else None,
                party=str(row["party"]) if row["party"] else None,
                remarks=str(row["remarks"]) if row["remarks"] else None,
                is_reversal=bool(row["is_reversal"]),
                source_entity=source_entity,
                source_id=source_id,
                voucher_name=voucher_name,
            )
        )
    entries = tuple(entries_list)
    total_debit = _money(_dec(summary["debit"]))
    total_credit = _money(_dec(summary["credit"]))
    net = total_debit - total_credit
    # Normal-side presentation: the direction the statement shows the
    # account (assets and expenses debit-positive, the rest credit-positive).
    statement_amount = net if account.root_type in ("Asset", "Expense") else -net
    return DrillDownPage(
        account=account.id,
        account_code=account.code,
        account_name=account.name,
        root_type=account.root_type,
        is_group=account.is_group,
        from_date=from_date,
        to_date=to_date,
        total=int(summary["total"]),
        offset=offset,
        limit=limit,
        total_debit=total_debit,
        total_credit=total_credit,
        net=net,
        statement_amount=statement_amount,
        exclude_closing=exclude_closing,
        entries=entries,
    )
