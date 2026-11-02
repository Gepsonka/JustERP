"""Accounting services for other modules (issue #59, ``ARCHITECTURE.md`` §10.7).

``accounting.posting`` is the posting facade over the general ledger:
invoices and payments (issues #60/#61) post balanced vouchers through
``ctx.services.optional("accounting.posting")`` instead of touching the
ledger tables themselves. Reads (trial balance, subtree balances) sit
beside it so reports and the API share one implementation. Money stays
:class:`~decimal.Decimal`, never float; rounding follows the currency's
own ``decimal_places`` and ``rounding`` rule from masterdata when that
module is enabled, half-up to 2 places otherwise.
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

import asyncpg
from erp_core import errors
from erp_core.ledger import LedgerEntry, post_entries

from erp_accounting.posting import (
    BASE_PLACES,
    FISCAL_PERIOD,
    FISCAL_YEAR,
    GL_ENTRY,
    MAX_VOUCHER_LINES,
    _check_magnitude,
    _check_scale,
    _guard_error,
    _line_places,
    _require_finite,
)

__all__ = [
    "POSTING_SERVICE",
    "GLVoucherLine",
    "PostingService",
    "account_subtree_balance",
    "close_period",
    "closing_lines_for_year",
    "generate_periods",
    "get_balance",
    "post_gl_voucher",
    "reopen_period",
    "trial_balance",
]

#: Service name other modules ask the registry for (``ARCHITECTURE.md`` §10.7).
POSTING_SERVICE: Final = "accounting.posting"


@dataclass(frozen=True, slots=True)
class GLVoucherLine:
    """One balanced leg of a general-ledger voucher (base currency).

    Exactly one of ``debit`` / ``credit`` is non-zero; both are
    non-negative. The transaction currency travels alongside when it
    differs from base (``transaction_currency`` / ``transaction_amount``
    / ``exchange_rate``); ``party_type`` / ``party`` name the counterparty
    (a Customer, Supplier, …) without linking to it — invoices own their
    masters, the ledger only records them.
    """

    account_id: UUID
    debit: Decimal = Decimal(0)
    credit: Decimal = Decimal(0)
    transaction_currency: str | None = None
    transaction_amount: Decimal | None = None
    exchange_rate: Decimal | None = None
    party_type: str | None = None
    party: str | None = None
    remarks: str | None = None


async def post_gl_voucher(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    voucher_type: str,
    voucher_id: UUID,
    posting_date: date,
    lines: list[GLVoucherLine],
    fiscal_year_id: UUID | None = None,
) -> list[UUID]:
    """Post a balanced voucher to the general ledger (same transaction).

    The contract invoices and payments (issues #60/#61) use: every line
    names a live, enabled leaf account with exactly one side non-zero,
    and total debits equal total credits — violations fail with a clear
    error before anything posts. The deferred ``gl_voucher_balanced``
    trigger re-checks the sums at commit, so even a partially posted
    voucher can never commit unbalanced. The caller commits; a rollback
    discards rows, cache changes and locks together.
    """
    if not lines:
        raise errors.ValidationError(
            "GL voucher needs at least one line",
            field_errors=[{"field": "lines", "message": "at least one line is required"}],
        )
    if len(lines) > MAX_VOUCHER_LINES:
        raise errors.ValidationError(
            f"GL voucher holds at most {MAX_VOUCHER_LINES} lines",
            field_errors=[{"field": "lines", "message": f"at most {MAX_VOUCHER_LINES} lines"}],
        )
    total_debit = Decimal(0)
    total_credit = Decimal(0)
    for index, line in enumerate(lines):
        where = f"lines[{index}]"
        for side in ("debit", "credit"):
            _require_finite(getattr(line, side), where=where, field=side)
        account = await connection.fetchrow(
            "SELECT id, is_group, disabled, currency FROM accounting.account"
            " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
            line.account_id,
            tenant_id,
        )
        if account is None:
            raise errors.ValidationError(
                f"Invalid GL voucher: {where}.account is unknown",
                field_errors=[
                    {"field": f"{where}.account", "message": "account is unknown or deleted"}
                ],
            )
        if bool(account["is_group"]):
            raise errors.ValidationError(
                f"Invalid GL voucher: {where}.account is a group",
                field_errors=[{"field": f"{where}.account", "message": "groups hold no postings"}],
            )
        if bool(account["disabled"]):
            raise errors.ValidationError(
                f"Invalid GL voucher: {where}.account is disabled",
                field_errors=[{"field": f"{where}.account", "message": "account is disabled"}],
            )
        if line.debit < 0 or line.credit < 0:
            raise errors.ValidationError(
                f"Invalid GL voucher: {where} amounts must be non-negative",
                field_errors=[{"field": where, "message": "amounts must be non-negative"}],
            )
        if not ((line.debit > 0 and line.credit == 0) or (line.credit > 0 and line.debit == 0)):
            raise errors.ValidationError(
                f"Invalid GL voucher: {where} needs exactly one side non-zero",
                field_errors=[
                    {"field": where, "message": "exactly one of debit/credit must be non-zero"}
                ],
            )
        account_currency = str(account["currency"]).strip().upper() if account["currency"] else None
        txn_currency = (
            str(line.transaction_currency).strip().upper() if line.transaction_currency else None
        )
        if (
            txn_currency is not None
            and account_currency is not None
            and txn_currency != account_currency
        ):
            raise errors.ValidationError(
                f"Invalid GL voucher: {where}.transaction_currency"
                f" {txn_currency!r} does not match the account currency"
                f" {account_currency!r}",
                field_errors=[
                    {
                        "field": f"{where}.transaction_currency",
                        "message": "must match the account currency",
                    }
                ],
            )
        places = await _line_places(
            connection,
            tenant_id=tenant_id,
            txn_currency=txn_currency,
            validate_currency=True,
        )
        _check_scale(line.debit, BASE_PLACES, where=where, field="debit", voucher="GL voucher")
        _check_scale(line.credit, BASE_PLACES, where=where, field="credit", voucher="GL voucher")
        _check_magnitude(line.debit, where=where, field="debit", voucher="GL voucher")
        _check_magnitude(line.credit, where=where, field="credit", voucher="GL voucher")
        if line.transaction_amount is not None:
            _require_finite(line.transaction_amount, where=where, field="transaction_amount")
            _check_scale(
                line.transaction_amount,
                places,
                where=where,
                field="transaction_amount",
                voucher="GL voucher",
            )
            _check_magnitude(
                line.transaction_amount,
                where=where,
                field="transaction_amount",
                voucher="GL voucher",
            )
        if line.exchange_rate is not None:
            _require_finite(line.exchange_rate, where=where, field="exchange_rate")
            _check_scale(
                line.exchange_rate,
                6,
                where=where,
                field="exchange_rate",
                voucher="GL voucher",
            )
            _check_magnitude(
                line.exchange_rate,
                where=where,
                field="exchange_rate",
                voucher="GL voucher",
            )
        if (
            txn_currency is not None
            and line.transaction_amount is not None
            and line.exchange_rate is not None
        ):
            expected = (line.transaction_amount * line.exchange_rate).quantize(
                Decimal(1).scaleb(-BASE_PLACES), rounding="ROUND_HALF_UP"
            )
            base = line.debit if line.debit > 0 else line.credit
            if round(abs(base - expected), BASE_PLACES) != 0:
                raise errors.ValidationError(
                    f"Invalid GL voucher: {where} converts to"
                    f" {expected} at the posting rate, not {base}",
                    field_errors=[
                        {
                            "field": where,
                            "message": "transaction legs must convert to the base leg",
                        }
                    ],
                )
        total_debit += line.debit
        total_credit += line.credit
    if total_debit != total_credit:
        raise errors.ValidationError(
            f"Invalid GL voucher: debits ({total_debit}) must equal credits ({total_credit})",
            field_errors=[{"field": "lines", "message": "debits must equal credits"}],
        )
    closed = await connection.fetchval(
        "SELECT 1 FROM accounting.fiscal_period"
        " WHERE tenant_id = $1 AND deleted_at IS NULL AND is_closed"
        " AND $2 BETWEEN start_date AND end_date LIMIT 1",
        tenant_id,
        posting_date,
    )
    if closed is not None:
        raise errors.ValidationError(
            f"Invalid GL voucher: posting date {posting_date} falls in a closed period",
            field_errors=[{"field": "posting_date", "message": "falls in a closed period"}],
        )
    if fiscal_year_id is None:
        fiscal_year_id = await connection.fetchval(
            "SELECT id FROM accounting.fiscal_year"
            " WHERE tenant_id = $1 AND deleted_at IS NULL"
            " AND $2 BETWEEN start_date AND end_date ORDER BY start_date LIMIT 1",
            tenant_id,
            posting_date,
        )
        fiscal_year_id = UUID(str(fiscal_year_id)) if fiscal_year_id is not None else None
    if fiscal_year_id is None:
        configured = await connection.fetchval(
            "SELECT 1 FROM accounting.fiscal_year"
            " WHERE tenant_id = $1 AND deleted_at IS NULL LIMIT 1",
            tenant_id,
        )
        if configured is not None:
            raise errors.ValidationError(
                f"Invalid GL voucher: posting date {posting_date} falls in no fiscal year",
                field_errors=[{"field": "posting_date", "message": "falls in no fiscal year"}],
            )
    try:
        return await post_entries(
            connection,
            tenant_id=tenant_id,
            entity_key=GL_ENTRY,
            source_entity=voucher_type,
            source_id=voucher_id,
            entries=[
                LedgerEntry(
                    dimensions={"account": line.account_id},
                    amounts={"debit": line.debit, "credit": line.credit},
                    extra={
                        "posting_date": posting_date,
                        "transaction_currency": line.transaction_currency,
                        "transaction_amount": line.transaction_amount,
                        "exchange_rate": line.exchange_rate,
                        "party_type": line.party_type,
                        "party": line.party,
                        "remarks": line.remarks,
                        "fiscal_year": fiscal_year_id,
                    },
                )
                for line in lines
            ],
        )
    except asyncpg.RaiseError as exc:
        raise _guard_error(exc) from exc


async def get_balance(
    connection: asyncpg.Connection, *, tenant_id: UUID, account_id: UUID
) -> Decimal:
    """Net balance (debit minus credit) of one account from the cache.

    Unknown accounts read as zero — a missing cache row and an empty
    account are the same accounting answer. Every query filters the
    tenant explicitly, so the service is safe on any tenant-scoped
    connection.
    """
    row = await connection.fetchrow(
        "SELECT debit, credit FROM accounting.gl_entry_balance"
        " WHERE tenant_id = $1 AND account = $2 AND deleted_at IS NULL",
        tenant_id,
        account_id,
    )
    if row is None:
        return Decimal(0)
    return Decimal(str(row["debit"])) - Decimal(str(row["credit"]))


async def account_subtree_balance(
    connection: asyncpg.Connection, *, tenant_id: UUID, account_id: UUID
) -> Decimal:
    """Net balance of an account plus everything below it in the tree.

    Walks the chart of accounts with a tenant-scoped recursive CTE (the
    same shape the ``descendant_of`` filter compiles to) and sums the
    balance cache over the anchor and its descendants — the primitive
    subtree reports (#62) build on. Corrupted loops cannot hang the walk:
    each level carries a visited-path guard.
    """
    total = await connection.fetchval(
        "WITH RECURSIVE subtree(id, path) AS ("
        " SELECT id, ARRAY[id] FROM accounting.account"
        "  WHERE id = $2 AND tenant_id = $1 AND deleted_at IS NULL"
        " UNION ALL"
        " SELECT c.id, s.path || c.id FROM accounting.account c"
        "  JOIN subtree s ON c.parent_account = s.id"
        " WHERE c.tenant_id = $1 AND c.deleted_at IS NULL"
        "   AND NOT (c.id = ANY (s.path)))"
        " SELECT COALESCE(SUM(b.debit - b.credit), 0)"
        " FROM subtree s LEFT JOIN accounting.gl_entry_balance b"
        "   ON b.account = s.id AND b.tenant_id = $1 AND b.deleted_at IS NULL",
        tenant_id,
        account_id,
    )
    return Decimal(str(total))


async def trial_balance(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    as_of: date | None = None,
    fiscal_year_id: UUID | None = None,
) -> list[dict[str, Any]]:
    """Trial-balance rows: per-account debit/credit sums over posted entries.

    Reads the entries (not the cache) so one period or an as-of date
    filters exactly: ``fiscal_year_id`` scopes to that year's entries,
    ``as_of`` caps the posting date, both together intersect. Every row
    carries the account, its root/type labels, and the summed legs as
    :class:`Decimal` — callers render debit minus credit and check the
    column totals agree (they always do: unbalanced vouchers cannot
    commit). Tenant-scoped; foreign years read as empty, never as errors
    that leak existence.
    """
    clauses = ["e.tenant_id = $1", "e.deleted_at IS NULL"]
    params: list[Any] = [tenant_id]
    if fiscal_year_id is not None:
        # By posting date, not the denormalised year link (issue #59
        # review): pre-year entries belong to the year's books by date,
        # exactly like the year-end closing sums them.
        year = await connection.fetchrow(
            "SELECT start_date, end_date FROM accounting.fiscal_year"
            " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
            fiscal_year_id,
            tenant_id,
        )
        if year is None:
            return []
        params.extend([year["start_date"], year["end_date"]])
        clauses.append(f"e.posting_date BETWEEN ${len(params) - 1} AND ${len(params)}")
    if as_of is not None:
        params.append(as_of)
        clauses.append(f"e.posting_date <= ${len(params)}")
    rows = await connection.fetch(
        "SELECT e.account AS account_id, a.account_code, a.account_name,"
        " a.root_type, a.account_type,"
        " COALESCE(SUM(e.debit), 0) AS debit, COALESCE(SUM(e.credit), 0) AS credit"
        " FROM accounting.gl_entry e"
        " JOIN accounting.account a ON a.id = e.account"
        " AND a.tenant_id = e.tenant_id AND a.deleted_at IS NULL"
        f" WHERE {' AND '.join(clauses)}"
        " GROUP BY e.account, a.account_code, a.account_name, a.root_type, a.account_type"
        " ORDER BY a.account_code",
        *params,
    )
    return [
        {
            "account": UUID(str(row["account_id"])),
            "account_code": str(row["account_code"]),
            "account_name": str(row["account_name"]),
            "root_type": str(row["root_type"]),
            "account_type": str(row["account_type"]),
            "debit": Decimal(str(row["debit"])),
            "credit": Decimal(str(row["credit"])),
        }
        for row in rows
    ]


async def generate_periods(
    connection: asyncpg.Connection, *, tenant_id: UUID, fiscal_year_id: UUID
) -> list[UUID]:
    """Generate the twelve monthly periods of a fiscal year (idempotent).

    Existing months (matched by year and name) are left alone, so
    re-running after a tenant edits a period never clobbers it. Years
    that end mid-month still get twelve rows: the last period is clipped
    to the year's end date. Returns the period ids in calendar order.
    """
    year = await connection.fetchrow(
        "SELECT id, start_date, end_date FROM accounting.fiscal_year"
        " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
        fiscal_year_id,
        tenant_id,
    )
    if year is None:
        raise errors.NotFound(f"Unknown {FISCAL_YEAR} {fiscal_year_id} in this tenant")
    start: date = year["start_date"]
    end: date = year["end_date"]
    ids: list[UUID] = []
    cursor = date(start.year, start.month, 1)
    while cursor <= end:
        _days = calendar.monthrange(cursor.year, cursor.month)[1]
        month_end = date(cursor.year, cursor.month, _days)
        period_start = max(cursor, start)
        period_end = min(month_end, end)
        period_name = f"{cursor.year}-{cursor.month:02d}"
        existing = await connection.fetchval(
            "SELECT id FROM accounting.fiscal_period"
            " WHERE tenant_id = $1 AND fiscal_year = $2 AND period_name = $3"
            " AND deleted_at IS NULL",
            tenant_id,
            fiscal_year_id,
            period_name,
        )
        if existing is None:
            row = await connection.fetchrow(
                "INSERT INTO accounting.fiscal_period"
                " (tenant_id, name, fiscal_year, period_name, start_date, end_date,"
                "  owner_id, created_by, modified_by)"
                " VALUES ($1, $2, $3, $4, $5, $6, $7, $7, $7) RETURNING id",
                tenant_id,
                period_name,
                fiscal_year_id,
                period_name,
                period_start,
                period_end,
                None,
            )
            assert row is not None
            ids.append(UUID(str(row["id"])))
        else:
            ids.append(UUID(str(existing)))
        if cursor.month == 12:
            cursor = date(cursor.year + 1, 1, 1)
        else:
            cursor = date(cursor.year, cursor.month + 1, 1)
    return ids


async def close_period(connection: asyncpg.Connection, *, tenant_id: UUID, period_id: UUID) -> None:
    """Close one period: every earlier period of the tenant closes first.

    The order spans fiscal years (issue #59 review): 2027-01 cannot
    close while any 2026 period is open. The row is locked ``FOR
    UPDATE`` and re-checked inside the transaction, so two concurrent
    closes serialize instead of racing; a concurrent posting into the
    period (share-locked by the posting guard) commits first, then the
    close lands on the posted books. Closing is one-way through this
    path; reopening is explicit (:func:`reopen_period`), permissioned
    at the route (Accounts Manager) and audit-logged by the standard
    entity audit trail plus the period row itself.
    """
    period = await connection.fetchrow(
        "SELECT id, start_date, is_closed FROM accounting.fiscal_period"
        " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL FOR UPDATE",
        period_id,
        tenant_id,
    )
    if period is None:
        raise errors.NotFound(f"Unknown {FISCAL_PERIOD} {period_id} in this tenant")
    if bool(period["is_closed"]):
        return
    open_earlier = await connection.fetchval(
        "SELECT 1 FROM accounting.fiscal_period"
        " WHERE tenant_id = $1 AND deleted_at IS NULL"
        " AND NOT is_closed AND start_date < $2 LIMIT 1",
        tenant_id,
        period["start_date"],
    )
    if open_earlier is not None:
        raise errors.ValidationError(
            "Periods must close in order: an earlier period is still open",
            field_errors=[{"field": "is_closed", "message": "close earlier periods first"}],
        )
    await connection.execute(
        "UPDATE accounting.fiscal_period SET is_closed = true WHERE id = $1 AND tenant_id = $2",
        period_id,
        tenant_id,
    )


async def reopen_period(
    connection: asyncpg.Connection, *, tenant_id: UUID, period_id: UUID
) -> None:
    """Reopen one closed period (explicit, permissioned, audit-logged).

    The standard entity audit trail records who reopened what and when;
    the year itself stays closed until :func:`close_year` runs again, so
    a reopened December never silently uncloses the year.
    """
    locked = await connection.fetchval(
        "SELECT id FROM accounting.fiscal_period"
        " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL FOR UPDATE",
        period_id,
        tenant_id,
    )
    if locked is None:
        raise errors.NotFound(f"Unknown {FISCAL_PERIOD} {period_id} in this tenant")
    updated = await connection.fetchval(
        "UPDATE accounting.fiscal_period SET is_closed = false"
        " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL AND is_closed"
        " RETURNING id",
        period_id,
        tenant_id,
    )
    if updated is None:
        still = await connection.fetchval(
            "SELECT 1 FROM accounting.fiscal_period"
            " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
            period_id,
            tenant_id,
        )
        if still is None:
            raise errors.NotFound(f"Unknown {FISCAL_PERIOD} {period_id} in this tenant")


async def closing_lines_for_year(
    connection: asyncpg.Connection, *, tenant_id: UUID, fiscal_year_id: UUID
) -> list[dict[str, Any]]:
    """Net income/expense balances to close into retained earnings.

    Sums posted entries of the year's Income and Expense accounts (the
    same aggregation :func:`trial_balance` uses, scoped to the year) and
    returns one leg per non-zero account: the side that zeroes it. The
    caller offsets the total against retained earnings and submits the
    closing journal; a year with nothing to close yields no legs.
    """
    year = await connection.fetchrow(
        "SELECT start_date, end_date FROM accounting.fiscal_year"
        " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
        fiscal_year_id,
        tenant_id,
    )
    if year is None:
        raise errors.NotFound(f"Unknown {FISCAL_YEAR} {fiscal_year_id} in this tenant")
    # By posting date, not the denormalised year link (issue #59
    # review): entries posted before the year existed (or outside any
    # year) still belong to the year's books by date.
    rows = await connection.fetch(
        "SELECT e.account AS account_id, COALESCE(SUM(e.debit), 0) AS debit,"
        " COALESCE(SUM(e.credit), 0) AS credit"
        " FROM accounting.gl_entry e"
        " JOIN accounting.account a ON a.id = e.account"
        " AND a.tenant_id = e.tenant_id AND a.deleted_at IS NULL"
        " WHERE e.tenant_id = $1 AND e.deleted_at IS NULL"
        " AND e.posting_date BETWEEN $2 AND $3"
        " AND a.root_type IN ('Income', 'Expense')"
        " GROUP BY e.account",
        tenant_id,
        year["start_date"],
        year["end_date"],
    )
    legs: list[dict[str, Any]] = []
    for row in rows:
        net = Decimal(str(row["debit"])) - Decimal(str(row["credit"]))
        if net == 0:
            continue
        if net > 0:
            legs.append(
                {"account": UUID(str(row["account_id"])), "debit": Decimal(0), "credit": net}
            )
        else:
            legs.append(
                {"account": UUID(str(row["account_id"])), "debit": -net, "credit": Decimal(0)}
            )
    return legs


class PostingService:
    """Registry service behind ``accounting.posting`` (``ARCHITECTURE.md`` §10.7).

    Thin async facade over :func:`post_gl_voucher` (for invoices and
    payments, issues #60/#61) plus the balance reads, so other modules
    call one named service instead of querying ledger tables. All amounts
    stay :class:`~decimal.Decimal`.
    """

    async def post_voucher(
        self,
        connection: asyncpg.Connection,
        *,
        tenant_id: UUID,
        voucher_type: str,
        voucher_id: UUID,
        posting_date: date,
        lines: list[GLVoucherLine],
        fiscal_year_id: UUID | None = None,
    ) -> list[UUID]:
        """Post a balanced voucher (the #60/#61 contract)."""
        return await post_gl_voucher(
            connection,
            tenant_id=tenant_id,
            voucher_type=voucher_type,
            voucher_id=voucher_id,
            posting_date=posting_date,
            lines=lines,
            fiscal_year_id=fiscal_year_id,
        )

    async def get_balance(
        self, connection: asyncpg.Connection, *, tenant_id: UUID, account: UUID
    ) -> Decimal:
        """Net balance (debit minus credit) of one account."""
        return await get_balance(connection, tenant_id=tenant_id, account_id=account)

    async def get_subtree_balance(
        self, connection: asyncpg.Connection, *, tenant_id: UUID, account: UUID
    ) -> Decimal:
        """Net balance of an account and everything below it."""
        return await account_subtree_balance(connection, tenant_id=tenant_id, account_id=account)

    async def get_trial_balance(
        self,
        connection: asyncpg.Connection,
        *,
        tenant_id: UUID,
        as_of: date | None = None,
        fiscal_year_id: UUID | None = None,
    ) -> list[dict[str, Any]]:
        """Trial-balance rows, optionally as of a date or for one year."""
        return await trial_balance(
            connection, tenant_id=tenant_id, as_of=as_of, fiscal_year_id=fiscal_year_id
        )
