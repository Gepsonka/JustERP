"""Accounting table guards as write hooks (issue #359, epic #364).

The rules the database triggers used to hold now run as after-write hooks
on the module's tables, in the writer's transaction: every row written
through :mod:`erp_core.sdk` (document routes, posting services, jobs,
``on_install``) passes them, and a refusal undoes the write (the write
layer wraps hooked writes in a savepoint). They run only for tenants with
the accounting module enabled.

Every hook gets the whole statement batch and checks it with a few
set-based queries, never one per row. After hooks see the rows as stored
(dates and amounts evaluated, the new rows visible to their own queries),
so a check never has to interpret an unevaluated write expression.

What is linked is not checked here: foreign keys refuse a posting to an
account that does not exist, and a hard delete of an account with postings
or children or of a year with periods (a 409 in the resource API).

Refusals keep what users saw from the triggers:

- ledger rows (``accounting.gl_entry``) refuse with the guard's sentence
  as a 400 on ``lines``, the shape the posting paths gave a trigger
  error (:func:`erp_accounting.rules.map_db_error`);
- accounts, fiscal years and fiscal periods refuse with the generic
  "rejected by the database" 400 the resource API gave a trigger error;
  the reason goes to the log only. The document hooks
  (:mod:`erp_accounting.hooks`) give the clear early errors; these are the
  final guard for every write path.

Concurrency: the fiscal-year overlap check serializes a tenant's checks
by locking the tenant's ``core.tenant`` row ``FOR NO KEY UPDATE`` (the
overlap is between rows that may not exist yet, so the fiscal-year rows
cannot anchor it; the tenant row always exists); the period checks lock
their fiscal-year rows ``FOR NO KEY UPDATE`` in id order (periods of different
years cannot overlap, because years cannot); postings share-lock the
covering periods so a concurrent close waits. The voucher balance needs no
lock: a batch can only commit when its voucher balances with what is
already committed, so no interleaving commits an unbalanced voucher.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Sequence
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, localcontext
from typing import Any, Final, Literal
from uuid import UUID

from erp_core import errors
from erp_core.sdk import FeaturesView, WriteEvent, WriteHook, write_hooks
from erp_core.services import get_service_registry

from erp_accounting.posting import ACCOUNT, FISCAL_PERIOD, JOURNAL_ENTRY
from erp_accounting.rules import DEFAULT_PLACES, currency_places

__all__ = [
    "account_guards",
    "fiscal_year_frozen_dates",
    "fiscal_year_no_overlap",
    "fix_base_currency",
    "gl_posting_guards",
    "gl_voucher_balanced",
    "period_dates",
    "period_guards",
    "register_write_hooks",
]

logger = logging.getLogger(__name__)

MODULE: Final = "accounting"
FISCAL_YEAR: Final = "accounting.FiscalYear"

ACCOUNT_TABLE: Final = "accounting.account"
FISCAL_YEAR_TABLE: Final = "accounting.fiscal_year"
FISCAL_PERIOD_TABLE: Final = "accounting.fiscal_period"
GL_ENTRY_TABLE: Final = "accounting.gl_entry"

#: Feature and service of the module that configures the base currency.
BASE_CURRENCY_OWNER: Final = "invoicing.invoices"

#: Longest fiscal year, in days between start and end (18 months).
MAX_YEAR_DAYS: Final = 548

#: Columns whose update re-runs the fiscal-year overlap check.
_YEAR_RANGE_COLUMNS: Final = frozenset({"start_date", "end_date", "deleted_at", "tenant_id"})
#: Columns whose update re-runs the fiscal-period date check.
_PERIOD_DATE_COLUMNS: Final = frozenset(
    {"start_date", "end_date", "deleted_at", "tenant_id", "fiscal_year"}
)


def _rejected(entity_key: str, reason: str) -> errors.ValidationError:
    """The 400 the resource API gave a guard trigger's refusal.

    Trigger messages without the ``[user-facing]`` marker never reached the
    user: the response named the entity and "rejected by the database"
    with the ``invalid`` code (``erp_api.resource.errors``). The reason is
    logged server-side, as the API logged the trigger message.
    """
    logger.warning("Data violation on %s (write hook): %s", entity_key, reason)
    detail = "rejected by the database"
    return errors.ValidationError(
        f"Invalid {entity_key} values: {detail}",
        field_errors=[{"field": "body", "message": detail, "code": "invalid"}],
        code="invalid",
        params={"entity": entity_key},
    )


def _ledger_refused(message: str) -> errors.ValidationError:
    """The 400 the posting paths gave a ledger guard's refusal (``map_db_error``)."""
    return errors.ValidationError(message, field_errors=[{"field": "lines", "message": message}])


def _new_rows(event: WriteEvent) -> list[dict[str, Any]]:
    return [change.new for change in event.changes if change.new is not None]


def _posted_rows(event: WriteEvent) -> list[dict[str, Any]]:
    """Ledger rows the write appended (an insert, or an upsert's inserted rows).

    Ledger rows are append-only (the kernel's ledger rule, a kernel write
    hook, refuses updates), so an upsert's updated rows never land; every other
    operation appends nothing.
    """
    if event.op not in ("insert", "upsert"):
        return []
    return [change.new for change in event.changes if change.old is None and change.new]


def _ids(values: Iterable[Any]) -> list[UUID]:
    return sorted({UUID(str(value)) for value in values if value is not None})


def _deleted(row: dict[str, Any]) -> bool:
    return row.get("deleted_at") is not None


def _reruns(event: WriteEvent, columns: frozenset[str]) -> bool:
    """Whether an update assigns one of ``columns`` (inserts always run)."""
    return event.op != "update" or bool(event.assigned & columns)


async def _accounts_with_postings(event: WriteEvent, ids: Sequence[UUID]) -> set[UUID]:
    if not ids:
        return set()
    rows = await event.connection.fetch(
        "SELECT DISTINCT account FROM accounting.gl_entry"
        " WHERE tenant_id = $1 AND account = ANY($2::uuid[])",
        event.tenant_id,
        list(ids),
    )
    return {UUID(str(row["account"])) for row in rows}


async def _accounts_with_children(event: WriteEvent, ids: Sequence[UUID]) -> set[UUID]:
    if not ids:
        return set()
    rows = await event.connection.fetch(
        "SELECT DISTINCT parent_account FROM accounting.account"
        " WHERE tenant_id = $1 AND parent_account = ANY($2::uuid[]) AND deleted_at IS NULL",
        event.tenant_id,
        list(ids),
    )
    return {UUID(str(row["parent_account"])) for row in rows}


# ---------------------------------------------------------------------------
# Accounts
# ---------------------------------------------------------------------------
async def account_guards(event: WriteEvent) -> None:
    """Posted accounts keep their shape, parents are groups, history stays.

    Soft-deleting an account with ledger postings or live children is
    refused (its foreign keys refuse a hard delete); a new or moved parent must be a live group
    account of the tenant; a posted account keeps ``is_group`` and
    ``root_type``.
    """
    if event.op == "delete":
        return
    pairs = [(change.old, change.new) for change in event.changes if change.new is not None]
    removed = [new for old, new in pairs if _soft_deleted(old, new)]
    await _account_soft_deletes(event, removed)
    kept = [(old, new) for old, new in pairs if not _soft_deleted(old, new)]
    await _account_parents(event, [new for old, new in kept if _parent_moved(old, new)])
    await _account_shapes(event, [(old, new) for old, new in kept if old is not None])


def _soft_deleted(old: dict[str, Any] | None, new: dict[str, Any]) -> bool:
    return old is not None and not _deleted(old) and _deleted(new)


def _parent_moved(old: dict[str, Any] | None, new: dict[str, Any]) -> bool:
    parent = new.get("parent_account")
    return parent is not None and (old is None or old.get("parent_account") != parent)


async def _account_soft_deletes(event: WriteEvent, rows: Sequence[dict[str, Any]]) -> None:
    ids = _ids(row["id"] for row in rows)
    kept = await _accounts_with_postings(event, ids) | await _accounts_with_children(event, ids)
    for row in rows:
        if UUID(str(row["id"])) in kept:
            raise _rejected(
                ACCOUNT,
                f"Account {row['account_code']} cannot be deleted: it has history or children",
            )


async def _account_parents(event: WriteEvent, rows: Sequence[dict[str, Any]]) -> None:
    groups = await _live_parents(event, _ids(row["parent_account"] for row in rows))
    for row in rows:
        code = row["account_code"]
        is_group = groups.get(UUID(str(row["parent_account"])))
        if is_group is None:
            raise _rejected(ACCOUNT, f"Account {code} needs a parent in the same tenant")
        if not is_group:
            raise _rejected(ACCOUNT, f"Account {code} needs a group account as parent")


async def _account_shapes(
    event: WriteEvent, pairs: Sequence[tuple[dict[str, Any], dict[str, Any]]]
) -> None:
    posted = await _accounts_with_postings(event, _ids(new["id"] for _, new in pairs))
    for old, new in pairs:
        if UUID(str(new["id"])) not in posted:
            continue
        code = new["account_code"]
        if bool(new["is_group"]) != bool(old["is_group"]):
            raise _rejected(
                ACCOUNT, f"Account {code} cannot change group state: it has ledger postings"
            )
        if new["root_type"] != old["root_type"]:
            raise _rejected(
                ACCOUNT, f"Account {code} cannot change root type: it has ledger postings"
            )


async def _live_parents(event: WriteEvent, ids: Sequence[UUID]) -> dict[UUID, bool]:
    """``is_group`` of the live accounts among ``ids`` (absent: missing)."""
    if not ids:
        return {}
    rows = await event.connection.fetch(
        "SELECT id, is_group FROM accounting.account"
        " WHERE tenant_id = $1 AND id = ANY($2::uuid[]) AND deleted_at IS NULL",
        event.tenant_id,
        list(ids),
    )
    return {UUID(str(row["id"])): bool(row["is_group"]) for row in rows}


# ---------------------------------------------------------------------------
# Fiscal years
# ---------------------------------------------------------------------------
async def fiscal_year_frozen_dates(event: WriteEvent) -> None:
    """A closed fiscal year's dates are frozen: reopen it first."""
    if event.op == "delete":
        return
    for change in event.changes:
        old, new = change.old, change.new
        if old is None or new is None or not old.get("is_closed"):
            continue
        if new["start_date"] != old["start_date"] or new["end_date"] != old["end_date"]:
            raise _rejected(
                FISCAL_YEAR, f"Fiscal year {old['year_name']} cannot change dates: it is closed"
            )


async def fiscal_year_no_overlap(event: WriteEvent) -> None:
    """Live fiscal years of one tenant never overlap and span at most 18 months.

    Locks the tenant's ``core.tenant`` row ``FOR NO KEY UPDATE`` before the
    overlap query, so two transactions writing overlapping years can never
    both commit (the second waits, then sees the first's committed row),
    also when the tenant has no year yet. ``NO KEY UPDATE`` leaves the
    ``FOR KEY SHARE`` locks of foreign keys to the tenant unblocked.
    """
    if event.op == "delete" or not _reruns(event, _YEAR_RANGE_COLUMNS):
        return
    live = [row for row in _new_rows(event) if not _deleted(row)]
    if not live:
        return
    # An end before the start never gets here: the range CHECK refuses the
    # statement first, with the same 400.
    for row in live:
        if (row["end_date"] - row["start_date"]).days > MAX_YEAR_DAYS:
            raise _rejected(FISCAL_YEAR, f"Fiscal year {row['year_name']} is longer than 18 months")
    await event.connection.execute(
        "SELECT 1 FROM core.tenant WHERE id = $1 FOR NO KEY UPDATE", event.tenant_id
    )
    clashing = await _overlapping(event, "accounting.fiscal_year", live)
    for row in live:
        if UUID(str(row["id"])) in clashing:
            raise _rejected(
                FISCAL_YEAR,
                f"Fiscal year {row['year_name']} overlaps another year of this tenant",
            )


async def _overlapping(event: WriteEvent, table: str, rows: Sequence[dict[str, Any]]) -> set[UUID]:
    """Ids among ``rows`` whose date range overlaps another live row of ``table``."""
    clashes = await event.connection.fetch(
        f"SELECT DISTINCT n.id FROM {table} other,"  # noqa: S608 - fixed table names
        " unnest($2::uuid[], $3::date[], $4::date[]) AS n(id, start_date, end_date)"
        " WHERE other.tenant_id = $1 AND other.id <> n.id AND other.deleted_at IS NULL"
        " AND daterange(other.start_date, other.end_date, '[]')"
        " && daterange(n.start_date, n.end_date, '[]')",
        event.tenant_id,
        [UUID(str(row["id"])) for row in rows],
        [row["start_date"] for row in rows],
        [row["end_date"] for row in rows],
    )
    return {UUID(str(row["id"])) for row in clashes}


# ---------------------------------------------------------------------------
# Fiscal periods
# ---------------------------------------------------------------------------
async def period_guards(event: WriteEvent) -> None:
    """A closed period cannot be deleted (hard or soft) or change its dates."""
    for change in event.changes:
        old, new = change.old, change.new
        if old is None or not old.get("is_closed"):
            continue
        name = old["period_name"]
        if new is None:
            raise _rejected(FISCAL_PERIOD, f"Fiscal period {name} cannot be deleted: it is closed")
        if new["start_date"] != old["start_date"] or new["end_date"] != old["end_date"]:
            raise _rejected(
                FISCAL_PERIOD, f"Fiscal period {name} cannot change dates: it is closed"
            )
        if not _deleted(old) and _deleted(new):
            raise _rejected(FISCAL_PERIOD, f"Fiscal period {name} cannot be deleted: it is closed")


async def period_dates(event: WriteEvent) -> None:
    """Live periods sit inside their live fiscal year and never overlap.

    Locks the periods' fiscal-year rows ``FOR NO KEY UPDATE`` in id order
    before the overlap query (the foreign key of a new period already holds
    ``KEY SHARE`` on its year, so ``FOR UPDATE`` would deadlock two
    writers): periods of different years cannot overlap, so two transactions
    that could clash always queue on the same year row.
    """
    if event.op == "delete" or not _reruns(event, _PERIOD_DATE_COLUMNS):
        return
    live = [row for row in _new_rows(event) if not _deleted(row)]
    if not live:
        return
    # An end before the start never gets here: the range CHECK refuses the
    # statement first, with the same 400.
    years = await event.connection.fetch(
        "SELECT id, start_date, end_date FROM accounting.fiscal_year"
        " WHERE tenant_id = $1 AND id = ANY($2::uuid[]) AND deleted_at IS NULL"
        " ORDER BY id FOR NO KEY UPDATE",
        event.tenant_id,
        _ids(row["fiscal_year"] for row in live),
    )
    ranges = {UUID(str(year["id"])): (year["start_date"], year["end_date"]) for year in years}
    for row in live:
        name = row["period_name"]
        year = ranges.get(UUID(str(row["fiscal_year"])))
        if year is None:
            raise _rejected(
                FISCAL_PERIOD, f"Fiscal period {name} needs a fiscal year in the same tenant"
            )
        if row["start_date"] < year[0] or row["end_date"] > year[1]:
            raise _rejected(FISCAL_PERIOD, f"Fiscal period {name} falls outside its fiscal year")
    clashing = await _overlapping(event, "accounting.fiscal_period", live)
    for row in live:
        if UUID(str(row["id"])) in clashing:
            raise _rejected(
                FISCAL_PERIOD,
                f"Fiscal period {row['period_name']} overlaps another period of this tenant",
            )


# ---------------------------------------------------------------------------
# General ledger
# ---------------------------------------------------------------------------
async def gl_posting_guards(event: WriteEvent) -> None:
    """Every ledger row posts to a live account in an open period and year.

    Originals need a leaf, enabled account; reversals must mirror an
    original of the same voucher; closed periods (share-locked first, so a
    concurrent close waits) and closed fiscal years refuse, except the
    year's closing journal posted on the year's end date; transaction legs
    match the account currency, fit their currency places and convert to
    the base leg.
    """
    rows = _posted_rows(event)
    if not rows or event.tenant_id is None:  # ledger tables are tenant tables
        return
    accounts = await _posting_accounts(event, rows)
    originals = await _reversal_originals(event, rows)
    closing = await _closing_journals(event, rows)
    dated = [row for row in rows if not _is_closing(row, closing)]
    dates = sorted({row["posting_date"] for row in dated})
    closed_periods, years = await _period_and_year_state(event, dates)
    known_places = await currency_places(
        event.connection,
        tenant_id=event.tenant_id,
        codes=[
            row["transaction_currency"]
            for row in rows
            if row.get("transaction_currency") is not None
            and row.get("transaction_amount") is not None
            and row.get("exchange_rate") is not None
        ],
    )
    for row in rows:
        account = accounts.get(UUID(str(row["account"])))
        if account is None:
            raise _ledger_refused("GL posting refused: the account is deleted")
        if row.get("is_reversal"):
            _check_reversal(row, originals)
        else:
            _check_leaf(row, account)
        if not _is_closing(row, closing):
            _check_open(row["posting_date"], closed_periods, years)
        _check_currency(row, account["currency"], known_places)


def _check_leaf(row: dict[str, Any], account: dict[str, Any]) -> None:
    """Originals post to enabled leaves (reversals keep history reversible)."""
    if account["is_group"]:
        raise _ledger_refused(f"GL posting refused: account {row['account']} is a group")
    if account["disabled"]:
        raise _ledger_refused("GL posting refused: the account is disabled")


def _check_open(
    posting_date: date,
    closed_periods: Sequence[tuple[date, date]],
    years: Sequence[tuple[date, date, bool]],
) -> None:
    if any(start <= posting_date <= end for start, end in closed_periods):
        raise _ledger_refused(
            f"GL posting refused: posting date {posting_date} falls in a closed period"
        )
    if _year_closed(years, posting_date):
        raise _ledger_refused(
            f"GL posting refused: posting date {posting_date} falls in a closed fiscal year"
        )


async def _posting_accounts(
    event: WriteEvent, rows: Sequence[dict[str, Any]]
) -> dict[UUID, dict[str, Any]]:
    found = await event.connection.fetch(
        "SELECT id, is_group, disabled, currency FROM accounting.account"
        " WHERE tenant_id = $1 AND id = ANY($2::uuid[]) AND deleted_at IS NULL",
        event.tenant_id,
        _ids(row["account"] for row in rows),
    )
    return {UUID(str(row["id"])): dict(row) for row in found}


async def _reversal_originals(
    event: WriteEvent, rows: Sequence[dict[str, Any]]
) -> dict[UUID, dict[str, Any]]:
    wanted = _ids(row.get("reversal_of") for row in rows if row.get("is_reversal"))
    if not wanted:
        return {}
    found = await event.connection.fetch(
        "SELECT id, is_reversal, source_entity, source_id, account, debit, credit"
        " FROM accounting.gl_entry WHERE tenant_id = $1 AND id = ANY($2::uuid[])",
        event.tenant_id,
        wanted,
    )
    return {UUID(str(row["id"])): dict(row) for row in found}


def _check_reversal(row: dict[str, Any], originals: dict[UUID, dict[str, Any]]) -> None:
    link = row.get("reversal_of")
    original = originals.get(UUID(str(link))) if link is not None else None
    if (
        original is None
        or original["is_reversal"]
        or original["source_entity"] != row["source_entity"]
        or original["source_id"] != row["source_id"]
        or original["account"] != row["account"]
        or Decimal(original["debit"]) != -Decimal(row["debit"])
        or Decimal(original["credit"]) != -Decimal(row["credit"])
    ):
        raise _ledger_refused("GL posting refused: the reversal does not match its original")


async def _closing_journals(event: WriteEvent, rows: Sequence[dict[str, Any]]) -> dict[UUID, date]:
    """End dates of the closing journals among the rows' vouchers."""
    wanted = _ids(
        row["source_id"]
        for row in rows
        if row.get("source_entity") == JOURNAL_ENTRY and row.get("source_id") is not None
    )
    if not wanted:
        return {}
    found = await event.connection.fetch(
        "SELECT j.id, y.end_date FROM accounting.journal_entry j"
        " JOIN accounting.fiscal_year y ON y.id = j.fiscal_year AND y.tenant_id = $1"
        " WHERE j.tenant_id = $1 AND j.id = ANY($2::uuid[]) AND j.is_closing_entry"
        " AND j.deleted_at IS NULL AND y.deleted_at IS NULL",
        event.tenant_id,
        wanted,
    )
    return {UUID(str(row["id"])): row["end_date"] for row in found}


def _is_closing(row: dict[str, Any], closing: dict[UUID, date]) -> bool:
    if row.get("source_entity") != JOURNAL_ENTRY or row.get("source_id") is None:
        return False
    return bool(closing.get(UUID(str(row["source_id"]))) == row["posting_date"])


async def _period_and_year_state(
    event: WriteEvent, dates: Sequence[date]
) -> tuple[list[tuple[date, date]], list[tuple[date, date, bool]]]:
    """Closed periods covering ``dates`` (share-locked) and the covering years."""
    if not dates:
        return [], []
    periods = await event.connection.fetch(
        "SELECT p.id, p.start_date, p.end_date, p.is_closed FROM accounting.fiscal_period p"
        " WHERE p.tenant_id = $1 AND p.deleted_at IS NULL"
        " AND EXISTS (SELECT 1 FROM unnest($2::date[]) AS d(day)"
        "             WHERE d.day BETWEEN p.start_date AND p.end_date)"
        " ORDER BY p.id FOR SHARE",
        event.tenant_id,
        list(dates),
    )
    years = await event.connection.fetch(
        "SELECT y.start_date, y.end_date, y.is_closed FROM accounting.fiscal_year y"
        " WHERE y.tenant_id = $1 AND y.deleted_at IS NULL"
        " AND EXISTS (SELECT 1 FROM unnest($2::date[]) AS d(day)"
        "             WHERE d.day BETWEEN y.start_date AND y.end_date)"
        " ORDER BY y.start_date",
        event.tenant_id,
        list(dates),
    )
    closed = [(row["start_date"], row["end_date"]) for row in periods if row["is_closed"]]
    return closed, [(row["start_date"], row["end_date"], bool(row["is_closed"])) for row in years]


def _year_closed(years: Sequence[tuple[date, date, bool]], posting_date: date) -> bool:
    """Whether the earliest-starting year covering ``posting_date`` is closed."""
    for start, end, is_closed in years:  # ordered by start date
        if start <= posting_date <= end:
            return is_closed
    return False


def _check_currency(
    row: dict[str, Any], account_currency: str | None, known_places: dict[str, int] | None
) -> None:
    currency = row.get("transaction_currency")
    if currency is None:
        return
    if account_currency is not None and currency.upper() != account_currency.upper():
        raise _ledger_refused(
            f"GL posting refused: the transaction currency {currency}"
            f" does not match the account currency {account_currency}"
        )
    amount, rate = row.get("transaction_amount"), row.get("exchange_rate")
    if amount is None or rate is None:
        return
    places = (known_places or {}).get(currency.upper(), DEFAULT_PLACES)
    amount, rate = Decimal(amount), Decimal(rate)
    if _round(amount, places) != amount:
        raise _ledger_refused("GL posting refused: the transaction amount carries more decimals")
    base = abs(Decimal(row["debit"]) - Decimal(row["credit"]))
    with localcontext() as exact:
        # numeric multiplies exactly: give the product every digit it needs.
        exact.prec = sum(len(value.as_tuple().digits) for value in (amount, rate, base)) + 4
        expected = _round(amount * rate, 2)
        off = _round(abs(base - expected), 2) != 0
    if off:
        raise _ledger_refused(
            f"GL posting refused: the transaction amount {amount:f} at rate {rate:f}"
            f" does not convert to the base amount {base:f}"
        )


def _round(value: Decimal, places: int) -> Decimal:
    """Postgres ``round(numeric, places)``: halves round away from zero."""
    return value.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)


async def gl_voucher_balanced(event: WriteEvent) -> None:
    """Every ledger row names its voucher, and every voucher balances.

    One query sums each voucher of the batch over the stored ledger (the
    batch included): debits must equal credits. Posting writes a voucher
    in one batch, so a partial voucher fails exactly like an unbalanced
    one, and tenants never balance against each other.
    """
    rows = _posted_rows(event)
    for row in rows:
        if row.get("source_id") is None or not row.get("source_entity"):
            raise _ledger_refused(
                "GL posting refused: every entry needs a voucher (source document)"
            )
    vouchers = sorted({(str(row["source_entity"]), UUID(str(row["source_id"]))) for row in rows})
    if not vouchers:
        return
    unbalanced = await event.connection.fetch(
        "SELECT e.source_entity, e.source_id FROM accounting.gl_entry e"
        " JOIN unnest($2::text[], $3::uuid[]) AS v(source_entity, source_id)"
        " ON v.source_entity = e.source_entity AND v.source_id = e.source_id"
        " WHERE e.tenant_id = $1"
        " GROUP BY e.source_entity, e.source_id"
        " HAVING coalesce(sum(e.debit), 0) <> coalesce(sum(e.credit), 0)"
        " ORDER BY e.source_entity, e.source_id LIMIT 1",
        event.tenant_id,
        [entity for entity, _ in vouchers],
        [voucher_id for _, voucher_id in vouchers],
    )
    if unbalanced:
        entity, voucher_id = unbalanced[0]["source_entity"], unbalanced[0]["source_id"]
        raise _ledger_refused(
            f"GL posting refused: debits must equal credits for voucher {entity} {voucher_id}"
        )


async def fix_base_currency(event: WriteEvent) -> None:
    """Before an entry is appended, have the base currency written down (#443).

    Entries are stated in the base currency and carry no mark of their own,
    so whoever configures it holds it for this transaction and refuses a
    change afterwards. Invoicing does; without it there is none to fix. An
    entry does not show the currency either, so a default nobody chose stays
    open; invoices and payments have fixed theirs before they get here.
    """
    if event.op not in ("insert", "upsert") or event.tenant_id is None:
        return
    rows = await event.connection.fetch(
        "SELECT module FROM meta.tenant_module WHERE tenant_id = $1 AND state = 'enabled'",
        event.tenant_id,
    )
    features = FeaturesView(
        tenant_id=str(event.tenant_id), enabled={str(row["module"]) for row in rows}
    )
    services = get_service_registry()
    owner = services.optional(BASE_CURRENCY_OWNER)
    if owner is None or not await features.available(BASE_CURRENCY_OWNER):
        return
    await owner.book_base_currency(
        event.connection,
        tenant_id=event.tenant_id,
        services=services,
        features=features,
        only_chosen=True,
    )


#: (table, hook) in firing order; every hook runs after the write.
_HOOKS: Final = (
    (ACCOUNT_TABLE, account_guards),
    (FISCAL_YEAR_TABLE, fiscal_year_frozen_dates),
    (FISCAL_YEAR_TABLE, fiscal_year_no_overlap),
    (FISCAL_PERIOD_TABLE, period_guards),
    (FISCAL_PERIOD_TABLE, period_dates),
    (GL_ENTRY_TABLE, gl_posting_guards),
    (GL_ENTRY_TABLE, gl_voucher_balanced),
)


def register_write_hooks() -> None:
    """Register the accounting-owned write hooks (idempotent).

    Called from the module's registration; registering twice (several
    apps in one process, tests) keeps one copy of each hook.
    """
    after: list[tuple[str, WriteHook, Literal["before", "after"]]] = [
        (table, hook, "after") for table, hook in _HOOKS
    ]
    for table, hook, when in [*after, (GL_ENTRY_TABLE, fix_base_currency, "before")]:
        known = write_hooks.registrations(table, when)
        if not any(registration.hook is hook for registration in known):
            write_hooks.register(table, hook, when=when, module=MODULE)
