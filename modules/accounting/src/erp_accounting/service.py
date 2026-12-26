"""Accounting services for other modules (issue #59, ``ARCHITECTURE.md`` §10.7).

``accounting.posting`` is the posting facade over the general ledger:
invoices and payments (issues #60/#61) post balanced vouchers through
``ctx.services.optional("accounting.posting")`` instead of touching the
ledger tables themselves. Reads (trial balance, subtree balances and the
financial statements in :mod:`erp_accounting.statements`) sit beside it
so reports and the API share one implementation. Money stays
:class:`~decimal.Decimal`, never float; base legs carry the fixed
ledger scale of 2, transaction amounts fit their currency's
``decimal_places`` from masterdata when enabled (2 otherwise), and
conversion rounds half-up at base scale.
"""

from __future__ import annotations

import calendar
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

import asyncpg
from erp_core import errors
from erp_core.ledger import LedgerEntry, post_entries
from erp_core.sdk import NOW, Table, insert, update

from erp_accounting import rules, statements
from erp_accounting.posting import ACCOUNT, FISCAL_PERIOD, FISCAL_YEAR, GL_ENTRY

__all__ = [
    "POSTING_SERVICE",
    "ClosingLeg",
    "GLVoucherLine",
    "PostingService",
    "TrialBalanceRow",
    "VoucherLine",
    "YearCloseResult",
    "account_subtree_balance",
    "close_fiscal_year",
    "close_period",
    "closing_lines_for_year",
    "generate_periods",
    "get_balance",
    "get_balance_as_of",
    "get_currency_balance_as_of",
    "post_gl_voucher",
    "reopen_fiscal_year",
    "reopen_period",
    "trial_balance",
]

#: Service name other modules ask the registry for (``ARCHITECTURE.md`` §10.7).
POSTING_SERVICE: Final = "accounting.posting"

FISCAL_PERIOD_TABLE: Final = Table(
    "accounting.fiscal_period",
    columns=(
        "name",
        "fiscal_year",
        "period_name",
        "start_date",
        "end_date",
        "is_closed",
        "deleted_at",
        "owner_id",
        "created_by",
        "modified_by",
        "version",
        "modified_at",
    ),
)
FISCAL_YEAR_TABLE: Final = Table(
    "accounting.fiscal_year",
    columns=("is_closed", "closed_by", "closed_at", "version", "modified_at"),
)
JOURNAL_ENTRY_TABLE: Final = Table(
    "accounting.journal_entry", columns=("is_closing_entry", "version", "modified_at")
)


@dataclass(frozen=True, slots=True)
class GLVoucherLine:
    """One balanced leg of a general-ledger voucher (base currency).

    Exactly one of ``debit`` / ``credit`` is non-zero; both are finite
    and non-negative. The transaction currency travels alongside when it
    differs from base (``transaction_currency`` / ``transaction_amount``
    / ``exchange_rate``); ``party_type`` / ``party`` name the counterparty
    (a Customer, Supplier, …) without linking to it — invoices own their
    masters, the ledger only records them.

    Convenience only: :func:`post_gl_voucher` accepts plain mappings
    with the same keys (``account`` or ``account_id``, ``debit``,
    ``credit``, …) so callers in modules where ``erp_accounting`` is
    absent degrade without importing it — see the posting guide.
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


#: One voucher leg for :func:`post_gl_voucher`: a :class:`GLVoucherLine`
#: or a plain mapping with the same keys (``account`` or ``account_id``
#: plus ``debit``/``credit`` as Decimal, str or int — never float — and
#: the optional ``transaction_currency``/``transaction_amount``/
#: ``exchange_rate``/``party_type``/``party``/``remarks``). Mappings keep
#: the contract import-free for modules without the accounting feature.
VoucherLine = GLVoucherLine | Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class TrialBalanceRow:
    """One account's debit/credit sums over posted entries (issue #59)."""

    account: UUID
    account_code: str
    account_name: str
    root_type: str
    account_type: str
    debit: Decimal
    credit: Decimal


@dataclass(frozen=True, slots=True)
class ClosingLeg:
    """One zeroing leg of a year-end closing journal (issue #59)."""

    account: UUID
    debit: Decimal
    credit: Decimal


def _parse_voucher_line(raw: VoucherLine, *, index: int) -> GLVoucherLine:
    """Normalize one caller-supplied leg to :class:`GLVoucherLine` (400)."""
    where = f"lines[{index}]"
    if isinstance(raw, GLVoucherLine):
        for side in ("debit", "credit"):
            rules.require_finite(getattr(raw, side), where=where, field=side, voucher="GL voucher")
        if raw.transaction_amount is not None:
            rules.require_finite(
                raw.transaction_amount,
                where=where,
                field="transaction_amount",
                voucher="GL voucher",
            )
        if raw.exchange_rate is not None:
            rules.require_finite(
                raw.exchange_rate, where=where, field="exchange_rate", voucher="GL voucher"
            )
        return raw
    if not isinstance(raw, Mapping):
        raise errors.ValidationError(
            f"Invalid GL voucher: {where} must be a mapping or GLVoucherLine",
            field_errors=[{"field": where, "message": "must be a voucher leg"}],
        )
    try:
        account_id = UUID(str(raw.get("account", raw.get("account_id"))))
    except (ValueError, TypeError, AttributeError) as exc:
        raise errors.ValidationError(
            f"Invalid GL voucher: {where}.account is not a valid id",
            field_errors=[{"field": f"{where}.account", "message": "not a valid id"}],
        ) from exc

    def _amount(field: str, default: Decimal = Decimal(0)) -> Decimal:
        value = raw.get(field, default)
        if value is None:
            return default
        return rules.coerce_decimal(value, where=where, field=field, voucher="GL voucher")

    def _text(field: str) -> str | None:
        value = raw.get(field)
        if value is None:
            return None
        text = str(value).strip()
        return text or None

    txn_currency = _text("transaction_currency")
    return GLVoucherLine(
        account_id=account_id,
        debit=_amount("debit"),
        credit=_amount("credit"),
        transaction_currency=txn_currency.upper() if txn_currency else None,
        transaction_amount=(
            _amount("transaction_amount") if raw.get("transaction_amount") is not None else None
        ),
        exchange_rate=(_amount("exchange_rate") if raw.get("exchange_rate") is not None else None),
        party_type=_text("party_type"),
        party=_text("party"),
        remarks=_text("remarks"),
    )


async def _fiscal_year_of(
    connection: asyncpg.Connection, *, tenant_id: UUID, posting_date: date
) -> UUID | None:
    """The fiscal year of a posting date; ``None`` while the tenant has no year at all."""
    found = await connection.fetchval(
        "SELECT id FROM accounting.fiscal_year"
        " WHERE tenant_id = $1 AND deleted_at IS NULL"
        " AND $2 BETWEEN start_date AND end_date ORDER BY start_date LIMIT 1",
        tenant_id,
        posting_date,
    )
    if found is not None:
        return UUID(str(found))
    configured = await connection.fetchval(
        "SELECT 1 FROM accounting.fiscal_year WHERE tenant_id = $1 AND deleted_at IS NULL LIMIT 1",
        tenant_id,
    )
    if configured is not None:
        raise errors.ValidationError(
            f"Invalid GL voucher: posting date {posting_date} falls in no fiscal year",
            field_errors=[
                {
                    "field": "posting_date",
                    "code": "accounting.error.no_fiscal_year",
                    "message": "falls in no fiscal year",
                }
            ],
            code="accounting.error.no_fiscal_year",
            params={"date": posting_date.isoformat()},
        )
    return None


async def post_gl_voucher(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    voucher_type: str,
    voucher_id: UUID,
    posting_date: date,
    lines: Sequence[VoucherLine],
    fiscal_year_id: UUID | None = None,
    services: Any = None,
) -> list[UUID]:
    """Post a balanced voucher to the general ledger (same transaction).

    The contract invoices and payments (issues #60/#61) use: every line
    names a live, enabled leaf account with exactly one side non-zero,
    and total debits equal total credits — violations fail with a clear
    error before anything posts. The ``gl_voucher_balanced`` write hook
    re-checks the sums with the rows, so even a partially posted voucher
    can never land unbalanced. The caller commits; a rollback
    discards rows, cache changes and locks together.
    """
    if not lines:
        raise errors.ValidationError(
            "GL voucher needs at least one line",
            field_errors=[{"field": "lines", "message": "at least one line is required"}],
        )
    if len(lines) > rules.MAX_VOUCHER_LINES:
        raise errors.ValidationError(
            f"GL voucher holds at most {rules.MAX_VOUCHER_LINES} lines",
            field_errors=[
                {"field": "lines", "message": f"at most {rules.MAX_VOUCHER_LINES} lines"}
            ],
        )
    parsed = [_parse_voucher_line(raw, index=index) for index, raw in enumerate(lines)]
    # Every leg's currency rules from one ``masterdata.currency`` call;
    # without the provider amounts keep two transaction places.
    known = await rules.currency_places(
        connection,
        tenant_id=tenant_id,
        codes=[str(line.transaction_currency) for line in parsed if line.transaction_currency],
        services=services,
    )
    total_debit = Decimal(0)
    total_credit = Decimal(0)
    for index, line in enumerate(parsed):
        where = f"lines[{index}]"
        account_currency = await rules.check_postable_account(
            connection,
            tenant_id=tenant_id,
            account_id=line.account_id,
            where=where,
            voucher="GL voucher",
        )
        txn_currency = (
            str(line.transaction_currency).strip().upper() if line.transaction_currency else None
        )
        if txn_currency == "":
            txn_currency = None
        places = rules.txn_places(txn_currency=txn_currency, validate_currency=True, known=known)
        rules.check_line_amounts(
            debit=line.debit,
            credit=line.credit,
            txn_currency=txn_currency,
            txn_amount=line.transaction_amount,
            rate=line.exchange_rate,
            account_currency=account_currency,
            places=places,
            where=where,
            voucher="GL voucher",
        )
        total_debit += line.debit
        total_credit += line.credit
    if total_debit != total_credit:
        raise errors.ValidationError(
            f"Invalid GL voucher: debits ({total_debit}) must equal credits ({total_credit})",
            field_errors=[{"field": "lines", "message": "debits must equal credits"}],
        )
    await rules.check_open_period(
        connection, tenant_id=tenant_id, posting_date=posting_date, voucher="GL voucher"
    )
    if fiscal_year_id is None:
        fiscal_year_id = await _fiscal_year_of(
            connection, tenant_id=tenant_id, posting_date=posting_date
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
                for line in parsed
            ],
        )
    except rules.POSTING_DB_ERRORS as exc:
        raise rules.map_db_error(exc, voucher="GL voucher") from exc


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


async def get_balance_as_of(
    connection: asyncpg.Connection, *, tenant_id: UUID, account_id: UUID, as_of: date
) -> Decimal:
    """Net balance (debit minus credit) of one account through ``as_of``.

    Reads posted entries rather than the current cache, so a statement
    dated in the past reports the books as they stood on that date. The
    query is tenant-scoped and ignores deleted rows exactly like the
    ledger.
    """
    total = await connection.fetchval(
        "SELECT COALESCE(SUM(debit - credit), 0) FROM accounting.gl_entry"
        " WHERE tenant_id = $1 AND account = $2 AND deleted_at IS NULL"
        " AND posting_date <= $3",
        tenant_id,
        account_id,
        as_of,
    )
    return Decimal(str(total))


async def get_currency_balance_as_of(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    account_id: UUID,
    as_of: date,
    currency: str,
) -> tuple[Decimal, Decimal]:
    """Signed currency and base-only balances through ``as_of``.

    Returns ``(currency_amount, base_only)``. Currency amount sums the
    transaction amounts of entries whose transaction currency matches the
    requested one (sign taken from the debit/credit side, because reversal
    rows copy the original transaction amount). Base-only sums entries
    without transaction detail; callers convert that part with one quote
    at the statement date.
    """
    row = await connection.fetchrow(
        "SELECT"
        " COALESCE(SUM(CASE WHEN upper(transaction_currency) = upper($4)"
        "   THEN CASE WHEN debit > 0 THEN transaction_amount ELSE -transaction_amount END"
        "   ELSE 0 END), 0) AS currency_amount,"
        " COALESCE(SUM(CASE WHEN transaction_currency IS NULL THEN debit - credit ELSE 0 END), 0)"
        "   AS base_only"
        " FROM accounting.gl_entry"
        " WHERE tenant_id = $1 AND account = $2 AND deleted_at IS NULL"
        " AND posting_date <= $3",
        tenant_id,
        account_id,
        as_of,
        currency,
    )
    assert row is not None
    return Decimal(str(row["currency_amount"])), Decimal(str(row["base_only"]))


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
) -> list[TrialBalanceRow]:
    """Trial-balance rows: per-account debit/credit sums over posted entries.

    Reads the entries (not the cache) so one period or an as-of date
    filters exactly: ``fiscal_year_id`` scopes to that year's dates,
    ``as_of`` caps the posting date, both together intersect. Every row
    carries the account, its root/type labels, and the summed legs as
    :class:`Decimal` — callers render debit minus credit and check the
    column totals agree (they always do: unbalanced vouchers cannot
    commit). Tenant-scoped; foreign years read as empty, never as errors
    that leak existence.
    """
    clauses = ["e.deleted_at IS NULL"]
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
        f" WHERE e.tenant_id = $1 AND {' AND '.join(clauses)}"
        " GROUP BY e.account, a.account_code, a.account_name, a.root_type, a.account_type"
        " ORDER BY a.account_code",
        *params,
    )
    return [
        TrialBalanceRow(
            account=UUID(str(row["account_id"])),
            account_code=str(row["account_code"]),
            account_name=str(row["account_name"]),
            root_type=str(row["root_type"]),
            account_type=str(row["account_type"]),
            debit=Decimal(str(row["debit"])),
            credit=Decimal(str(row["credit"])),
        )
        for row in rows
    ]


async def generate_periods(
    connection: asyncpg.Connection, *, tenant_id: UUID, fiscal_year_id: UUID
) -> list[UUID]:
    """Generate the twelve monthly periods of a fiscal year (idempotent).

    Existing months (matched by year and name) are left alone, so
    re-running after a tenant edits a period never clobbers it. Years
    that end mid-month still get twelve rows: the last period is clipped
    to the year's end date. Returns the newly created period ids in
    calendar order (empty when everything already existed).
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
    created: list[UUID] = []
    cursor = date(start.year, start.month, 1)
    while cursor <= end:
        month_days = calendar.monthrange(cursor.year, cursor.month)[1]
        month_end = date(cursor.year, cursor.month, month_days)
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
            row = await insert(
                connection,
                FISCAL_PERIOD_TABLE,
                {
                    "name": period_name,
                    "fiscal_year": fiscal_year_id,
                    "period_name": period_name,
                    "start_date": period_start,
                    "end_date": period_end,
                    "owner_id": None,
                    "created_by": None,
                    "modified_by": None,
                },
                tenant_id=tenant_id,
            )
            created.append(UUID(str(row["id"])))
        if cursor.month == 12:
            cursor = date(cursor.year + 1, 1, 1)
        else:
            cursor = date(cursor.year, cursor.month + 1, 1)
    return created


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
    await update(
        connection, FISCAL_PERIOD_TABLE, period_id, {"is_closed": True}, tenant_id=tenant_id
    )


async def reopen_period(
    connection: asyncpg.Connection, *, tenant_id: UUID, period_id: UUID
) -> None:
    """Reopen one closed period (explicit, permissioned, audit-logged).

    The standard entity audit trail records who reopened what and when;
    the year itself stays closed until :func:`close_year` runs again, so
    a reopened December never silently uncloses the year.
    """
    # Locked first: the row cannot vanish between the lock and the
    # update, so one statement both re-checks and flips.
    updated = await update(
        connection,
        FISCAL_PERIOD_TABLE,
        period_id,
        {"is_closed": False},
        where={"deleted_at": None, "is_closed": True},
        tenant_id=tenant_id,
    )
    if updated is None:
        exists = await connection.fetchval(
            "SELECT 1 FROM accounting.fiscal_period"
            " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
            period_id,
            tenant_id,
        )
        if exists is None:
            raise errors.NotFound(f"Unknown {FISCAL_PERIOD} {period_id} in this tenant")
        # Already open: reopening is idempotent, nothing to do.


async def closing_lines_for_year(
    connection: asyncpg.Connection, *, tenant_id: UUID, fiscal_year_id: UUID
) -> list[ClosingLeg]:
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
    legs: list[ClosingLeg] = []
    for row in rows:
        net = Decimal(str(row["debit"])) - Decimal(str(row["credit"]))
        if net == 0:
            continue
        if net > 0:
            legs.append(
                ClosingLeg(account=UUID(str(row["account_id"])), debit=Decimal(0), credit=net)
            )
        else:
            legs.append(
                ClosingLeg(account=UUID(str(row["account_id"])), debit=-net, credit=Decimal(0))
            )
    return legs


@dataclass(frozen=True, slots=True)
class YearCloseResult:
    """Outcome of closing or reopening a fiscal year (issue #59)."""

    fiscal_year: UUID
    closing_entry: UUID | None


async def close_fiscal_year(
    engine: Any,
    year_id: UUID,
    retained_earnings_account: UUID,
    user_id: UUID,
) -> YearCloseResult:
    """Close a fiscal year: every period closed, then a closing journal.

    Locks the year row and re-checks inside the transaction, so two
    concurrent closes serialize and the loser returns without posting a
    second journal. Computes the year's Income/Expense nets, submits one
    closing Journal Entry (each balance to zero, offset against retained
    earnings), and marks the year closed with the closer and timestamp.
    A year with no income/expense postings closes with no journal. The
    retained account must be an enabled Equity leaf, validated early.
    """
    from erp_core.sdk import create_document, read_document, submit_document

    from erp_accounting.posting import JOURNAL_ENTRY as _JE

    tenant_id = UUID(str(engine.tenant_id))
    connection = engine.tx.connection
    year = await read_document(engine, FISCAL_YEAR, year_id)
    locked = await connection.fetchrow(
        "SELECT is_closed FROM accounting.fiscal_year"
        " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL FOR NO KEY UPDATE",
        year_id,
        tenant_id,
    )
    if locked is None:
        raise errors.NotFound(f"Unknown {FISCAL_YEAR} {year_id} in this tenant")
    if bool(locked["is_closed"]):
        return YearCloseResult(fiscal_year=year_id, closing_entry=None)
    period_count = await connection.fetchval(
        "SELECT count(*) FROM accounting.fiscal_period"
        " WHERE tenant_id = $1 AND fiscal_year = $2 AND deleted_at IS NULL",
        tenant_id,
        year_id,
    )
    if int(period_count) == 0:
        raise errors.ValidationError(
            "The year cannot close before its periods exist",
            field_errors=[{"field": "is_closed", "message": "generate the periods first"}],
        )
    open_period = await connection.fetchval(
        "SELECT 1 FROM accounting.fiscal_period"
        " WHERE tenant_id = $1 AND fiscal_year = $2 AND deleted_at IS NULL"
        " AND NOT is_closed LIMIT 1",
        tenant_id,
        year_id,
    )
    if open_period is not None:
        raise errors.ValidationError(
            "The year cannot close while a period is still open",
            field_errors=[{"field": "is_closed", "message": "close every period first"}],
        )
    retained = await read_document(engine, ACCOUNT, retained_earnings_account)
    if (
        str(retained.get("root_type")) != "Equity"
        or bool(retained.get("is_group"))
        or bool(retained.get("disabled"))
    ):
        raise errors.ValidationError(
            "The retained-earnings account must be an enabled Equity leaf",
            field_errors=[
                {
                    "field": "retained_earnings_account",
                    "message": "must be an enabled Equity leaf",
                }
            ],
        )
    legs = await closing_lines_for_year(connection, tenant_id=tenant_id, fiscal_year_id=year_id)
    closing_id: UUID | None = None
    if legs:
        offset = sum((leg.credit - leg.debit for leg in legs), Decimal(0))
        lines: list[dict[str, object]] = [
            {
                "account": str(leg.account),
                "debit": format(leg.debit, "f"),
                "credit": format(leg.credit, "f"),
            }
            for leg in legs
        ]
        if offset > 0:
            lines.append(
                {
                    "account": str(retained_earnings_account),
                    "debit": format(offset, "f"),
                    "credit": "0",
                }
            )
        elif offset < 0:
            lines.append(
                {
                    "account": str(retained_earnings_account),
                    "debit": "0",
                    "credit": format(-offset, "f"),
                }
            )
        created = await create_document(
            engine,
            _JE,
            {
                "posting_date": str(year["end_date"]),
                "fiscal_year": str(year_id),
                "remarks": f"Year-end closing {year.get('year_name', year_id)}",
                "lines": lines,
            },
        )
        draft_id = UUID(str(created["id"]))
        # The flag is read-only in metadata (tenants can never set it),
        # so the close path stamps it directly — and re-reads the
        # version, because the kernel's version-bump write hook (#358)
        # moves it on every content-changing UPDATE.
        marked = await update(
            connection,
            JOURNAL_ENTRY_TABLE,
            draft_id,
            {"is_closing_entry": True},
            tenant_id=tenant_id,
        )
        assert marked is not None
        submitted = await submit_document(
            engine,
            _JE,
            draft_id,
            {"version": int(marked["version"])},
            skip_workflow="closing entry computed by the fiscal year close",
        )
        closing_id = UUID(str(submitted["id"]))
    await update(
        connection,
        FISCAL_YEAR_TABLE,
        year_id,
        {"is_closed": True, "closed_by": str(user_id), "closed_at": NOW},
        tenant_id=tenant_id,
    )
    return YearCloseResult(fiscal_year=year_id, closing_entry=closing_id)


async def reopen_fiscal_year(
    engine: Any, year_id: UUID, *, cancel_closing_entry: bool = False
) -> YearCloseResult:
    """Reopen a closed fiscal year, explicitly (issue #59).

    Locks the year row like the close path so a reopen racing a close
    sees the final state. The year opens first and the closing journal
    unwinds after: the cancel refuses while its year is still closed,
    so the audit-logged reopen must land before it. The closing journal
    stays posted unless ``cancel_closing_entry`` is set, in which case
    it is cancelled (appending reversals, never edits).
    """
    from erp_core.sdk import cancel_document, read_document

    from erp_accounting.posting import JOURNAL_ENTRY as _JE

    tenant_id = UUID(str(engine.tenant_id))
    connection = engine.tx.connection
    await read_document(engine, FISCAL_YEAR, year_id)
    locked = await connection.fetchrow(
        "SELECT is_closed FROM accounting.fiscal_year"
        " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL FOR NO KEY UPDATE",
        year_id,
        tenant_id,
    )
    if locked is None:
        raise errors.NotFound(f"Unknown {FISCAL_YEAR} {year_id} in this tenant")
    await update(
        connection,
        FISCAL_YEAR_TABLE,
        year_id,
        {"is_closed": False, "closed_by": None, "closed_at": None},
        tenant_id=tenant_id,
    )
    if cancel_closing_entry:
        row = await connection.fetchrow(
            "SELECT id, version FROM accounting.journal_entry"
            " WHERE tenant_id = $1 AND fiscal_year = $2 AND is_closing_entry"
            " AND docstatus = 1 AND deleted_at IS NULL"
            " ORDER BY created_at DESC LIMIT 1",
            tenant_id,
            year_id,
        )
        if row is not None:
            await cancel_document(
                engine,
                _JE,
                UUID(str(row["id"])),
                {"version": int(row["version"])},
                skip_workflow="closing entry reversed by the fiscal year reopen",
            )
    return YearCloseResult(fiscal_year=year_id, closing_entry=None)


class PostingService:
    """Registry service behind ``accounting.posting`` (``ARCHITECTURE.md`` §10.7).

    Thin async facade over :func:`post_gl_voucher` (for invoices and
    payments, issues #60/#61) plus the balance reads and financial
    statements (issue #62), so other modules call one named service
    instead of querying ledger tables. All amounts stay
    :class:`~decimal.Decimal`.
    """

    async def has_entries(self, connection: asyncpg.Connection, *, tenant_id: UUID) -> bool:
        """Whether the tenant's general ledger holds any entry, reversed ones included."""
        return bool(
            await connection.fetchval(
                "SELECT EXISTS (SELECT 1 FROM accounting.gl_entry WHERE tenant_id = $1)",
                tenant_id,
            )
        )

    async def foreign_currency_drafts(
        self, connection: asyncpg.Connection, *, tenant_id: UUID
    ) -> int:
        """How many draft journal entries have a line converted from another currency."""
        return int(
            await connection.fetchval(
                "SELECT count(DISTINCT e.id) FROM accounting.journal_entry e"
                " JOIN accounting.journal_entry_line l"
                " ON l.tenant_id = e.tenant_id AND l.parent_id = e.id"
                " WHERE e.tenant_id = $1 AND e.docstatus = 0 AND e.deleted_at IS NULL"
                " AND l.deleted_at IS NULL"
                " AND (l.exchange_rate IS NOT NULL OR l.transaction_currency <> '')",
                tenant_id,
            )
        )

    async def check_posting_date(
        self, connection: asyncpg.Connection, *, tenant_id: UUID, posting_date: date
    ) -> None:
        """Refuse a date the ledger is closed for, or that no fiscal year covers.

        :meth:`post_voucher` checks this itself. It is for a document that has
        nothing to post, such as an invoice worth zero, and still must not
        appear or disappear in a closed period.
        """
        await rules.check_open_period(
            connection, tenant_id=tenant_id, posting_date=posting_date, voucher="GL voucher"
        )
        await _fiscal_year_of(connection, tenant_id=tenant_id, posting_date=posting_date)

    async def post_voucher(
        self,
        connection: asyncpg.Connection,
        *,
        tenant_id: UUID,
        voucher_type: str,
        voucher_id: UUID,
        posting_date: date,
        lines: Sequence[VoucherLine],
        fiscal_year_id: UUID | None = None,
        services: Any = None,
    ) -> list[UUID]:
        """Post a balanced voucher (the #60/#61 contract).

        ``services`` is the caller's registry; currency rules come from its
        ``masterdata.currency`` (else the process registry's).
        """
        return await post_gl_voucher(
            connection,
            tenant_id=tenant_id,
            voucher_type=voucher_type,
            voucher_id=voucher_id,
            posting_date=posting_date,
            lines=lines,
            fiscal_year_id=fiscal_year_id,
            services=services,
        )

    async def get_balance(
        self, connection: asyncpg.Connection, *, tenant_id: UUID, account: UUID
    ) -> Decimal:
        """Net balance (debit minus credit) of one account."""
        return await get_balance(connection, tenant_id=tenant_id, account_id=account)

    async def get_balance_as_of(
        self,
        connection: asyncpg.Connection,
        *,
        tenant_id: UUID,
        account: UUID,
        as_of: date,
    ) -> Decimal:
        """Net balance of one account through ``as_of`` (posted entries)."""
        return await get_balance_as_of(
            connection, tenant_id=tenant_id, account_id=account, as_of=as_of
        )

    async def get_currency_balance_as_of(
        self,
        connection: asyncpg.Connection,
        *,
        tenant_id: UUID,
        account: UUID,
        as_of: date,
        currency: str,
    ) -> tuple[Decimal, Decimal]:
        """Signed currency and base-only balances through ``as_of``."""
        return await get_currency_balance_as_of(
            connection,
            tenant_id=tenant_id,
            account_id=account,
            as_of=as_of,
            currency=currency,
        )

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
    ) -> list[TrialBalanceRow]:
        """Trial-balance rows, optionally as of a date or for one year."""
        return await trial_balance(
            connection, tenant_id=tenant_id, as_of=as_of, fiscal_year_id=fiscal_year_id
        )

    async def get_trial_balance_statement(
        self,
        connection: asyncpg.Connection,
        *,
        tenant_id: UUID,
        periods: Sequence[statements.StatementPeriodLike],
    ) -> statements.TrialBalanceReport:
        """Trial balance with opening, movement and closing columns (#62)."""
        return await statements.trial_balance(connection, tenant_id=tenant_id, periods=periods)

    async def get_profit_and_loss(
        self,
        connection: asyncpg.Connection,
        *,
        tenant_id: UUID,
        periods: Sequence[statements.StatementPeriodLike],
    ) -> statements.ProfitAndLossReport:
        """Income and expense over the given periods, grouped by the chart."""
        return await statements.profit_and_loss(connection, tenant_id=tenant_id, periods=periods)

    async def get_balance_sheet(
        self,
        connection: asyncpg.Connection,
        *,
        tenant_id: UUID,
        periods: Sequence[statements.StatementPeriodLike],
    ) -> statements.BalanceSheetReport:
        """Assets, liabilities and equity at the given as-of dates."""
        return await statements.balance_sheet(connection, tenant_id=tenant_id, periods=periods)

    async def get_statement_drilldown(
        self,
        connection: asyncpg.Connection,
        *,
        tenant_id: UUID,
        account: UUID,
        from_date: date | None = None,
        to_date: date | None = None,
        limit: int = 50,
        offset: int = 0,
        exclude_closing: bool = False,
    ) -> statements.DrillDownPage:
        """Ledger entries behind one statement line, paged with totals."""
        return await statements.drill_down(
            connection,
            tenant_id=tenant_id,
            account_id=account,
            from_date=from_date,
            to_date=to_date,
            limit=limit,
            offset=offset,
            exclude_closing=exclude_closing,
        )
