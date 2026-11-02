"""Journal posting: submit-time validation plus ledger writes (issue #59).

Submitting a Journal Entry posts one ``accounting.GLEntry`` row per line
through :func:`erp_core.ledger.post_entries` in the same transaction;
the deferred ``gl_voucher_balanced`` constraint trigger refuses an
unbalanced voucher at commit (including a partially posted one), so the
Python-side balance check is a clear early error and the database is the
final guarantee. Cancelling appends reversals through
:func:`erp_core.ledger.reverse_entries` (idempotent).

All functions take an explicit tenant-scoped engine connection and never
commit: the submit/cancel pipeline owns the transaction, so a refusal
rolls everything back together (``ARCHITECTURE.md`` §20).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

import asyncpg
from erp_core import errors
from erp_core.ledger import LedgerEntry, LedgerReversal, post_entries, reverse_entries

from erp_accounting import rules

__all__ = [
    "ACCOUNT",
    "FISCAL_PERIOD",
    "FISCAL_YEAR",
    "GL_ENTRY",
    "JOURNAL_ENTRY",
    "JOURNAL_ENTRY_LINE",
    "JournalLine",
    "build_ledger_entries",
    "post_journal_entry",
    "reverse_journal_entry",
    "validate_journal_lines",
]

#: Entity keys owned by this module.
ACCOUNT: Final = "accounting.Account"
FISCAL_YEAR: Final = "accounting.FiscalYear"
FISCAL_PERIOD: Final = "accounting.FiscalPeriod"
JOURNAL_ENTRY: Final = "accounting.JournalEntry"
JOURNAL_ENTRY_LINE: Final = "accounting.JournalEntryLine"
GL_ENTRY: Final = "accounting.GLEntry"


@dataclass(frozen=True, slots=True)
class JournalLine:
    """One validated voucher leg, ready to post (base currency)."""

    account_id: UUID
    debit: Decimal
    credit: Decimal
    posting_date: date
    transaction_currency: str | None = None
    transaction_amount: Decimal | None = None
    exchange_rate: Decimal | None = None
    party_type: str | None = None
    party: str | None = None
    remarks: str | None = None


async def _entry_row(
    connection: asyncpg.Connection, *, tenant_id: UUID, entry_id: UUID
) -> dict[str, Any]:
    """Load the Journal Entry row tenant-scoped (404 for foreign rows)."""
    row = await connection.fetchrow(
        "SELECT id, posting_date, docstatus, is_closing_entry"
        " FROM accounting.journal_entry WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
        entry_id,
        tenant_id,
    )
    if row is None:
        raise errors.NotFound(f"Unknown {JOURNAL_ENTRY} document {entry_id}")
    return dict(row)


async def _line_rows(
    connection: asyncpg.Connection, *, tenant_id: UUID, entry_id: UUID
) -> list[dict[str, Any]]:
    """Load the entry's lines in posting order."""
    rows = await connection.fetch(
        "SELECT account, debit, credit, transaction_currency, transaction_amount,"
        " exchange_rate, party_type, party, remarks"
        " FROM accounting.journal_entry_line"
        " WHERE tenant_id = $1 AND parent_id = $2 AND parent_field = 'lines'"
        " AND deleted_at IS NULL ORDER BY idx ASC, id ASC",
        tenant_id,
        entry_id,
    )
    return [dict(row) for row in rows]


async def validate_journal_lines(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    entry_id: UUID,
    validate_currency: bool = False,
) -> tuple[date, list[JournalLine]]:
    """Validate a draft Journal Entry for posting (submit path).

    Checks the entry is a draft with at least one line, every line names
    a live, enabled leaf account (groups hold no postings), exactly one
    side is non-zero and non-negative, and the document balances (total
    debits equal total credits). Linked masters are re-checked live: a
    draft outlives its masters, so submit refuses what the write path
    accepted. Returns the posting date plus the validated lines.
    """
    entry = await _entry_row(connection, tenant_id=tenant_id, entry_id=entry_id)
    if int(entry["docstatus"]) != 0:
        raise errors.ValidationError(
            f"{JOURNAL_ENTRY} {entry_id} is not a draft and cannot be posted",
            field_errors=[{"field": "docstatus", "message": "only drafts can be posted"}],
        )
    raw_posting = entry["posting_date"]
    posting_date = (
        raw_posting if isinstance(raw_posting, date) else date.fromisoformat(str(raw_posting))
    )
    raw_lines = await _line_rows(connection, tenant_id=tenant_id, entry_id=entry_id)
    if not raw_lines:
        raise errors.ValidationError(
            f"{JOURNAL_ENTRY} needs at least one line to post",
            field_errors=[{"field": "lines", "message": "at least one line is required"}],
        )
    if len(raw_lines) > rules.MAX_VOUCHER_LINES:
        raise errors.ValidationError(
            f"{JOURNAL_ENTRY} holds at most {rules.MAX_VOUCHER_LINES} lines",
            field_errors=[
                {"field": "lines", "message": f"at most {rules.MAX_VOUCHER_LINES} lines"}
            ],
        )
    voucher = f"{JOURNAL_ENTRY} document"
    lines: list[JournalLine] = []
    for index, raw in enumerate(raw_lines):
        where = f"lines[{index}]"
        try:
            account_id = UUID(str(raw["account"]))
        except (ValueError, TypeError) as exc:
            raise errors.ValidationError(
                f"Invalid {voucher}: {where}.account is not a valid id",
                field_errors=[{"field": f"{where}.account", "message": "not a valid id"}],
            ) from exc
        account_currency = await rules.check_postable_account(
            connection,
            tenant_id=tenant_id,
            account_id=account_id,
            where=where,
            voucher=voucher,
        )
        debit = rules.coerce_decimal(raw["debit"], where=where, field="debit", voucher=voucher)
        credit = rules.coerce_decimal(raw["credit"], where=where, field="credit", voucher=voucher)
        txn_amount = None
        if raw["transaction_amount"] is not None:
            txn_amount = rules.coerce_decimal(
                raw["transaction_amount"],
                where=where,
                field="transaction_amount",
                voucher=voucher,
            )
            if txn_amount < 0:
                raise errors.ValidationError(
                    f"Invalid {voucher}: {where}.transaction_amount must be non-negative",
                    field_errors=[
                        {
                            "field": f"{where}.transaction_amount",
                            "message": "must be non-negative",
                        }
                    ],
                )
        rate = None
        if raw["exchange_rate"] is not None:
            rate = rules.coerce_decimal(
                raw["exchange_rate"], where=where, field="exchange_rate", voucher=voucher
            )
            if rate <= 0:
                raise errors.ValidationError(
                    f"Invalid {voucher}: {where}.exchange_rate must be positive",
                    field_errors=[
                        {"field": f"{where}.exchange_rate", "message": "must be positive"}
                    ],
                )
        txn_currency = (
            str(raw["transaction_currency"]).strip().upper()
            if raw["transaction_currency"]
            else None
        )
        if txn_currency == "":
            txn_currency = None
        places = await rules.txn_places(
            connection,
            tenant_id=tenant_id,
            txn_currency=txn_currency,
            validate_currency=validate_currency,
        )
        rules.check_line_amounts(
            debit=debit,
            credit=credit,
            txn_currency=txn_currency,
            txn_amount=txn_amount,
            rate=rate,
            account_currency=account_currency,
            places=places,
            where=where,
            voucher=voucher,
        )
        lines.append(
            JournalLine(
                account_id=account_id,
                debit=debit,
                credit=credit,
                posting_date=posting_date,
                transaction_currency=txn_currency,
                transaction_amount=txn_amount,
                exchange_rate=rate,
                party_type=str(raw["party_type"]) if raw["party_type"] else None,
                party=str(raw["party"]) if raw["party"] else None,
                remarks=str(raw["remarks"]) if raw["remarks"] else None,
            )
        )
    # The year-end closing journal posts into its (closed) year by
    # design; the database guard exempts it the same way (migration
    # 0003), so the submit-time check skips it too.
    if not bool(entry.get("is_closing_entry")):
        closed = await connection.fetchval(
            "SELECT 1 FROM accounting.fiscal_period"
            " WHERE tenant_id = $1 AND deleted_at IS NULL AND is_closed"
            " AND $2 BETWEEN start_date AND end_date LIMIT 1",
            tenant_id,
            posting_date,
        )
        if closed is not None:
            raise errors.ValidationError(
                f"Invalid {JOURNAL_ENTRY} document: posting date {posting_date} falls"
                " in a closed period",
                field_errors=[{"field": "posting_date", "message": "falls in a closed period"}],
            )
    total_debit = sum((line.debit for line in lines), Decimal(0))
    total_credit = sum((line.credit for line in lines), Decimal(0))
    if total_debit != total_credit:
        raise errors.ValidationError(
            f"Invalid {JOURNAL_ENTRY} document: debits ({total_debit})"
            f" must equal credits ({total_credit})",
            field_errors=[{"field": "lines", "message": "debits must equal credits"}],
        )
    if total_debit <= 0:
        raise errors.ValidationError(
            f"Invalid {JOURNAL_ENTRY} document: the voucher total must be positive",
            field_errors=[{"field": "lines", "message": "the voucher total must be positive"}],
        )
    if validate_currency:
        await _validate_currency_codes(connection, tenant_id=tenant_id, lines=lines)
    return posting_date, lines


async def _validate_currency_codes(
    connection: asyncpg.Connection, *, tenant_id: UUID, lines: list[JournalLine]
) -> None:
    """Check line currency codes against ``masterdata.Currency`` (gated).

    Runs only when the caller enabled ``masterdata.currency``: a missing
    table reads as skip (the module left mid-request), never as a failure
    — codes stay plain ISO text without the module (§9.12).
    """
    for line in lines:
        code = line.transaction_currency
        if not code:
            continue
        try:
            async with connection.transaction():
                found = await connection.fetchval(
                    "SELECT 1 FROM masterdata.currency"
                    " WHERE tenant_id = $1 AND code = $2 AND active AND deleted_at IS NULL",
                    tenant_id,
                    code,
                )
        except asyncpg.UndefinedTableError:
            return
        if found is None:
            raise errors.ValidationError(
                f"Invalid {JOURNAL_ENTRY} document: currency {code!r} is not active",
                field_errors=[
                    {"field": "transaction_currency", "message": f"{code!r} is not active"}
                ],
            )


def build_ledger_entries(
    posting_date: date, lines: list[JournalLine], *, fiscal_year_id: UUID | None = None
) -> list[LedgerEntry]:
    """Map validated lines to ledger postings (one row per line).

    The voucher stays atomic: every leg posts in one ``post_entries``
    call, so either all legs land or none does — the books can never see
    half a voucher. Voucher details (posting date, currency, party,
    fiscal year) ride each row as ledger ``extra`` in the same INSERT;
    the deferred balance trigger re-checks the sums at commit, whatever
    code posted the rows.
    """
    postings: list[LedgerEntry] = []
    for line in lines:
        postings.append(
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
        )
    return postings


async def post_journal_entry(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    entry_id: UUID,
    validate_currency: bool = False,
) -> list[UUID]:
    """Validate and post a draft Journal Entry (submit path, same txn).

    A line against a group or disabled account, a one-sided violation,
    or an unbalanced voucher is refused with a clear error and nothing
    is posted: validation, inserts and the balance cache move in the
    caller's transaction, and the deferred balance trigger guards the
    commit.
    """
    posting_date, lines = await validate_journal_lines(
        connection, tenant_id=tenant_id, entry_id=entry_id, validate_currency=validate_currency
    )
    fiscal_year_id = await _resolve_fiscal_year(
        connection, tenant_id=tenant_id, entry_id=entry_id, posting_date=posting_date
    )
    entries = build_ledger_entries(posting_date, lines, fiscal_year_id=fiscal_year_id)
    try:
        return await post_entries(
            connection,
            tenant_id=tenant_id,
            entity_key=GL_ENTRY,
            source_entity=JOURNAL_ENTRY,
            source_id=entry_id,
            entries=entries,
        )
    except (asyncpg.RaiseError, asyncpg.CheckViolationError) as exc:
        raise rules.map_db_error(exc, voucher=f"{JOURNAL_ENTRY} document") from exc


async def _resolve_fiscal_year(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    entry_id: UUID,
    posting_date: date,
) -> UUID | None:
    """Resolve the fiscal year covering ``posting_date`` (if any).

    The entry's explicit ``fiscal_year`` wins when it covers the posting
    date (a mismatch is refused: the voucher would land in the wrong
    year); otherwise the year containing the date is picked up, and
    tenants without any fiscal setup post with no year attached.
    """
    named = await connection.fetchval(
        "SELECT fiscal_year FROM accounting.journal_entry WHERE id = $1 AND tenant_id = $2",
        entry_id,
        tenant_id,
    )
    if named is not None:
        covers = await connection.fetchval(
            "SELECT 1 FROM accounting.fiscal_year"
            " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL"
            " AND $3 BETWEEN start_date AND end_date",
            UUID(str(named)),
            tenant_id,
            posting_date,
        )
        if covers is None:
            raise errors.ValidationError(
                f"Invalid {JOURNAL_ENTRY} document:"
                " the fiscal year does not cover the posting date",
                field_errors=[
                    {
                        "field": "fiscal_year",
                        "message": "the fiscal year does not cover the posting date",
                    }
                ],
            )
        return UUID(str(named))
    found = await connection.fetchval(
        "SELECT id FROM accounting.fiscal_year"
        " WHERE tenant_id = $1 AND deleted_at IS NULL"
        " AND $2 BETWEEN start_date AND end_date ORDER BY start_date LIMIT 1",
        tenant_id,
        posting_date,
    )
    if found is not None:
        return UUID(str(found))
    # Postings outside every configured fiscal year are refused once any
    # year exists (issue #59 review): silent off-year books would escape
    # the close. Tenants without any fiscal setup post freely.
    configured = await connection.fetchval(
        "SELECT 1 FROM accounting.fiscal_year WHERE tenant_id = $1 AND deleted_at IS NULL LIMIT 1",
        tenant_id,
    )
    if configured is not None:
        raise errors.ValidationError(
            f"Invalid {JOURNAL_ENTRY} document: posting date {posting_date}"
            " falls in no fiscal year",
            field_errors=[{"field": "posting_date", "message": "falls in no fiscal year"}],
        )
    return None


async def reverse_journal_entry(
    connection: asyncpg.Connection, *, tenant_id: UUID, entry_id: UUID
) -> list[LedgerReversal]:
    """Append reversal entries for a cancelled Journal Entry (same txn).

    Idempotent: a fully reversed source returns its existing reversals
    unchanged. Reversals land in the voucher's own period, so cancelling
    a voucher of a closed period (or closed year) is refused with a
    clear error telling the user to reopen it first — the database
    guard holds the same rule.
    """
    entry = await _entry_row(connection, tenant_id=tenant_id, entry_id=entry_id)
    if bool(entry.get("is_closing_entry")):
        # Closing is reversible only by the explicit reopen (issue #59
        # review): cancelling the closing journal while its year stays
        # closed would un-close income and expense behind a closed year.
        shut_year = await connection.fetchval(
            "SELECT 1 FROM accounting.journal_entry j"
            " JOIN accounting.fiscal_year y ON y.id = j.fiscal_year"
            " WHERE j.id = $1 AND j.tenant_id = $2 AND y.tenant_id = $2"
            " AND y.deleted_at IS NULL AND y.is_closed LIMIT 1",
            entry_id,
            tenant_id,
        )
        if shut_year is not None:
            raise errors.ValidationError(
                f"{JOURNAL_ENTRY} {entry_id} is a closing journal of a closed year",
                field_errors=[
                    {
                        "field": "docstatus",
                        "message": "reopen the fiscal year before cancelling",
                    }
                ],
            )
    else:
        raw_posting = entry["posting_date"]
        posting_date = (
            raw_posting if isinstance(raw_posting, date) else date.fromisoformat(str(raw_posting))
        )
        shut = await connection.fetchval(
            "SELECT 1 FROM accounting.fiscal_period"
            " WHERE tenant_id = $1 AND deleted_at IS NULL AND is_closed"
            " AND $2 BETWEEN start_date AND end_date LIMIT 1",
            tenant_id,
            posting_date,
        )
        if shut is None:
            shut = await connection.fetchval(
                "SELECT 1 FROM accounting.fiscal_year"
                " WHERE tenant_id = $1 AND deleted_at IS NULL AND is_closed"
                " AND $2 BETWEEN start_date AND end_date LIMIT 1",
                tenant_id,
                posting_date,
            )
        if shut is not None:
            raise errors.ValidationError(
                f"{JOURNAL_ENTRY} {entry_id} cannot be cancelled: its period is closed",
                field_errors=[
                    {
                        "field": "docstatus",
                        "message": "reopen the period before cancelling",
                    }
                ],
            )
    try:
        return await reverse_entries(
            connection, tenant_id=tenant_id, source_entity=JOURNAL_ENTRY, source_id=entry_id
        )
    except (asyncpg.RaiseError, asyncpg.CheckViolationError) as exc:
        raise rules.map_db_error(exc, voucher=f"{JOURNAL_ENTRY} document") from exc
