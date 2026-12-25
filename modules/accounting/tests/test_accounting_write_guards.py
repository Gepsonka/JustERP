"""Accounting table guards as write hooks (issue #359).

Balanced vouchers, the posting guards and the account, fiscal-year and
fiscal-period guards used to be database triggers; they are
accounting-owned after-write hooks now (``erp_accounting.guards``). Every
test writes through the write layer (``erp_core.sdk``), the path the
posting services, the resource API and jobs take, inside a transaction
that is rolled back, and fails when the hook is unregistered.

Ledger refusals keep the trigger's sentence as a 400 on ``lines`` (the
posting paths' mapping); account, year and period refusals keep the
resource API's generic "rejected by the database" 400 with the
``invalid`` code.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Awaitable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from erp_core import errors
from erp_core.sdk import delete, insert, insert_many, update, upsert_many
from erp_core.testing import create_app
from starlette.requests import Request
from test_accounting_helpers import (
    ACCOUNT_TABLE,
    ADMIN_DSN,
    FISCAL_PERIOD_TABLE,
    FISCAL_YEAR_TABLE,
    GL_ENTRY_TABLE,
    api_request,
    app_for,
    create_doc,
    submit_entry,
)

pytestmark = pytest.mark.db

ENTRY = "accounting.JournalEntry"
GONE = datetime(2026, 1, 1, tzinfo=UTC)


@dataclass
class Books:
    """A rolled-back transaction with a small chart and two fiscal years."""

    conn: asyncpg.Connection
    tenant: UUID
    other: UUID
    group: UUID
    cash: UUID
    income: UUID
    disabled: UUID
    euro: UUID
    foreign: UUID
    year: UUID
    closed_year: UUID
    january: UUID
    february: UUID

    def leg(self, account: UUID, debit: str, credit: str, voucher: UUID, **extra: Any) -> dict:
        row: dict[str, Any] = {
            "name": f"GLE-{uuid.uuid4().hex[:12]}",
            "account": account,
            "posting_date": extra.pop("posting_date", date(2026, 1, 10)),
            "debit": Decimal(debit),
            "credit": Decimal(credit),
            "source_entity": extra.pop("source_entity", ENTRY),
            "source_id": voucher,
            "owner_id": self.tenant,
        }
        row.update(extra)
        return row

    async def post(self, *legs: dict[str, Any]) -> list[dict[str, Any]]:
        return await insert_many(self.conn, GL_ENTRY_TABLE, list(legs), tenant_id=self.tenant)

    async def account(self, code: str, tenant: UUID | None = None, **values: Any) -> UUID:
        row = await insert(
            self.conn,
            ACCOUNT_TABLE,
            {
                "name": f"ACC-{code}-{uuid.uuid4().hex[:6]}",
                "account_code": code,
                "account_name": code,
                "root_type": values.pop("root_type", "Asset"),
                "owner_id": self.tenant,
                **values,
            },
            tenant_id=tenant or self.tenant,
        )
        return UUID(str(row["id"]))

    async def fiscal_year(self, name: str, start: date, end: date, **values: Any) -> UUID:
        row = await insert(
            self.conn,
            FISCAL_YEAR_TABLE,
            {
                "name": name,
                "year_name": name,
                "start_date": start,
                "end_date": end,
                "owner_id": self.tenant,
                **values,
            },
            tenant_id=self.tenant,
        )
        return UUID(str(row["id"]))

    async def period(self, year: UUID, name: str, start: date, end: date, **values: Any) -> UUID:
        row = await insert(
            self.conn,
            FISCAL_PERIOD_TABLE,
            {
                "name": f"FP-{name}-{uuid.uuid4().hex[:6]}",
                "fiscal_year": year,
                "period_name": name,
                "start_date": start,
                "end_date": end,
                "owner_id": self.tenant,
                **values,
            },
            tenant_id=self.tenant,
        )
        return UUID(str(row["id"]))


@pytest_asyncio.fixture
async def books(accounting_tenants: dict[str, Any]) -> AsyncIterator[Books]:
    conn = await asyncpg.connect(ADMIN_DSN)
    transaction = conn.transaction()
    await transaction.start()
    try:
        tenant = accounting_tenants["tenant_id"]
        seed = Books(conn, tenant, accounting_tenants["other"]["tenant_id"], *[uuid.uuid4()] * 10)
        seed.group = await seed.account("G-1000", is_group=True)
        seed.cash = await seed.account("G-1100", parent_account=seed.group)
        seed.income = await seed.account("G-4000", root_type="Income")
        seed.disabled = await seed.account("G-1900", disabled=True)
        seed.euro = await seed.account("G-1200", currency="EUR")
        seed.foreign = await seed.account("O-1000", tenant=seed.other)
        seed.year = await seed.fiscal_year("FY-G26", date(2026, 1, 1), date(2026, 12, 31))
        seed.closed_year = await seed.fiscal_year(
            "FY-G27", date(2027, 1, 1), date(2027, 12, 31), is_closed=True
        )
        seed.january = await seed.period(seed.year, "2026-01", date(2026, 1, 1), date(2026, 1, 31))
        seed.february = await seed.period(
            seed.year, "2026-02", date(2026, 2, 1), date(2026, 2, 28), is_closed=True
        )
        yield seed
    finally:
        await transaction.rollback()
        await conn.close()


async def _refused(write: Awaitable[Any]) -> errors.ValidationError:
    with pytest.raises(errors.ValidationError) as caught:
        await write
    return caught.value


async def _violates(constraint: str, books: Books, write: Awaitable[Any]) -> None:
    """The foreign key refuses the write; the transaction goes on."""
    with pytest.raises(asyncpg.ForeignKeyViolationError) as caught:
        async with books.conn.transaction():
            await write
    assert caught.value.constraint_name == constraint


def _assert_ledger_refusal(refused: errors.ValidationError, sentence: str) -> None:
    assert str(refused) == sentence
    assert refused.field_errors == [{"field": "lines", "message": sentence}]
    assert refused.code is None


def _assert_rejected(refused: errors.ValidationError, entity: str) -> None:
    assert str(refused) == f"Invalid {entity} values: rejected by the database"
    assert refused.field_errors == [
        {"field": "body", "message": "rejected by the database", "code": "invalid"}
    ]
    assert refused.code == "invalid"
    assert refused.params == {"entity": entity}


async def _rendered(exc: errors.ValidationError) -> tuple[int, dict[str, Any]]:
    """The API's problem response for ``exc`` (status and JSON body)."""
    handler = create_app().exception_handlers[errors.ValidationError]
    request = Request({"type": "http", "method": "POST", "path": "/", "headers": []})
    response = await handler(request, exc)
    return response.status_code, json.loads(bytes(response.body))


async def _ledger_count(books: Books, voucher: UUID) -> int:
    return int(
        await books.conn.fetchval(
            "SELECT count(*) FROM accounting.gl_entry WHERE tenant_id = $1 AND source_id = $2",
            books.tenant,
            voucher,
        )
    )


# ---------------------------------------------------------------------------
# gl_voucher_balanced
# ---------------------------------------------------------------------------
async def test_upserted_ledger_rows_pass_the_same_guards(books: Books) -> None:
    """An upsert appends ledger rows like an insert: the guards check them."""
    voucher = uuid.uuid4()
    for conflict in (None, ["name"]):
        refused = await _refused(
            upsert_many(
                books.conn,
                GL_ENTRY_TABLE,
                [books.leg(books.cash, "9", "0", voucher)],
                conflict=conflict,
                update=None,
                tenant_id=books.tenant,
            )
        )
        _assert_ledger_refusal(
            refused, f"GL posting refused: debits must equal credits for voucher {ENTRY} {voucher}"
        )
    refused = await _refused(
        upsert_many(
            books.conn,
            GL_ENTRY_TABLE,
            [books.leg(books.group, "9", "0", voucher), books.leg(books.income, "0", "9", voucher)],
            conflict=None,
            tenant_id=books.tenant,
        )
    )
    _assert_ledger_refusal(refused, f"GL posting refused: account {books.group} is a group")
    assert await _ledger_count(books, voucher) == 0


async def test_unbalanced_and_voucherless_postings_are_refused(books: Books) -> None:
    voucher = uuid.uuid4()
    refused = await _refused(books.post(books.leg(books.cash, "10", "0", voucher)))
    _assert_ledger_refusal(
        refused, f"GL posting refused: debits must equal credits for voucher {ENTRY} {voucher}"
    )
    assert await _ledger_count(books, voucher) == 0

    refused = await _refused(
        books.post(
            books.leg(books.cash, "10.01", "0", voucher),
            books.leg(books.income, "0", "10", voucher),
        )
    )
    assert "debits must equal credits" in str(refused)

    refused = await _refused(
        books.post(books.leg(books.cash, "10", "0", None), books.leg(books.income, "0", "10", None))
    )
    _assert_ledger_refusal(
        refused, "GL posting refused: every entry needs a voucher (source document)"
    )

    stored = await books.post(
        books.leg(books.cash, "10", "0", voucher), books.leg(books.income, "0", "10", voucher)
    )
    assert len(stored) == 2

    status, body = await _rendered(refused)
    assert status == 400
    assert body["detail"] == "GL posting refused: every entry needs a voucher (source document)"
    assert body["errors"] == [
        {
            "field": "lines",
            "message": "GL posting refused: every entry needs a voucher (source document)",
        }
    ]


async def test_concurrent_postings_never_commit_an_unbalanced_voucher(
    accounting_tenants: dict[str, Any],
) -> None:
    """Two transactions posting into one voucher at once.

    Balanced halves both commit; unbalanced halves (that would balance each
    other) are both refused: a batch lands only when its voucher balances
    with what is committed, so no interleaving commits an unbalanced voucher.
    """
    tenant = accounting_tenants["tenant_id"]
    app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    cash = await create_doc(
        app,
        "accounting.Account",
        {"account_code": "CC-1", "account_name": "C", "root_type": "Asset"},
    )
    income = await create_doc(
        app,
        "accounting.Account",
        {"account_code": "CC-4", "account_name": "I", "root_type": "Income"},
    )
    first, second = await asyncpg.connect(ADMIN_DSN), await asyncpg.connect(ADMIN_DSN)
    seed = Books(first, tenant, tenant, *[uuid.uuid4()] * 10)
    cash_id, income_id = UUID(cash["id"]), UUID(income["id"])

    async def post_in(conn: asyncpg.Connection, legs: list[dict[str, Any]]) -> None:
        async with conn.transaction():
            await insert_many(conn, GL_ENTRY_TABLE, legs, tenant_id=tenant)
            await asyncio.sleep(0.2)  # both transactions are open together

    try:
        balanced = uuid.uuid4()
        await asyncio.gather(
            post_in(
                first,
                [seed.leg(cash_id, "5", "0", balanced), seed.leg(income_id, "0", "5", balanced)],
            ),
            post_in(
                second,
                [seed.leg(cash_id, "7", "0", balanced), seed.leg(income_id, "0", "7", balanced)],
            ),
        )
        halves = uuid.uuid4()
        outcomes = await asyncio.gather(
            post_in(first, [seed.leg(cash_id, "9", "0", halves)]),
            post_in(second, [seed.leg(income_id, "0", "9", halves)]),
            return_exceptions=True,
        )
        assert all(isinstance(outcome, errors.ValidationError) for outcome in outcomes), outcomes
        totals = await first.fetch(
            "SELECT source_id, sum(debit) AS debit, sum(credit) AS credit FROM accounting.gl_entry"
            " WHERE tenant_id = $1 AND source_id = ANY($2::uuid[]) GROUP BY source_id",
            tenant,
            [balanced, halves],
        )
        assert [(row["debit"], row["credit"]) for row in totals] == [(Decimal(12), Decimal(12))]
    finally:
        await first.close()
        await second.close()


async def test_voucher_posting_checks_a_batch_in_constant_queries(books: Books) -> None:
    """The ledger guards cost the same number of queries for 2 legs and 40."""

    async def queries_for(legs: int) -> int:
        voucher = uuid.uuid4()
        rows = [books.leg(books.cash, "1", "0", voucher) for _ in range(legs // 2)]
        rows += [books.leg(books.income, "0", "1", voucher) for _ in range(legs // 2)]
        seen: list[str] = []

        def log(record: Any) -> None:
            seen.append(record.query)

        books.conn.add_query_logger(log)
        try:
            await books.post(*rows)
        finally:
            books.conn.remove_query_logger(log)
        return len(seen)

    small, large = await queries_for(2), await queries_for(40)
    assert small == large, (small, large)
    assert small <= 12, small


# ---------------------------------------------------------------------------
# gl_posting_guards
# ---------------------------------------------------------------------------
async def test_posting_guards_refuse_with_the_trigger_messages(books: Books) -> None:
    voucher = uuid.uuid4()

    def pair(account: UUID, **extra: Any) -> Any:
        return books.post(
            books.leg(account, "10", "0", voucher, **extra),
            books.leg(books.income, "0", "10", voucher, **extra),
        )

    gone = await books.account("G-1400", deleted_at=GONE)
    cases = [
        (pair(gone), "GL posting refused: the account is deleted"),
        (pair(books.group), f"GL posting refused: account {books.group} is a group"),
        (pair(books.disabled), "GL posting refused: the account is disabled"),
        (
            pair(books.cash, posting_date=date(2026, 2, 3)),
            "GL posting refused: posting date 2026-02-03 falls in a closed period",
        ),
        (
            pair(books.cash, posting_date=date(2027, 3, 3)),
            "GL posting refused: posting date 2027-03-03 falls in a closed fiscal year",
        ),
    ]
    for write, sentence in cases:
        _assert_ledger_refusal(await _refused(write), sentence)
    # A missing account and another tenant's are no rows the key can name.
    for account in (uuid.uuid4(), books.foreign):
        await _violates("fk_gl_entry_account", books, pair(account))
    assert await _ledger_count(books, voucher) == 0


async def test_posting_guards_check_transaction_currency(books: Books) -> None:
    voucher = uuid.uuid4()

    def foreign_leg(account: UUID, amount: str, rate: str, base: str) -> Any:
        return books.post(
            books.leg(
                account,
                base,
                "0",
                voucher,
                transaction_currency="EUR",
                transaction_amount=Decimal(amount),
                exchange_rate=Decimal(rate),
            ),
            books.leg(books.income, "0", base, voucher),
        )

    cases = [
        (
            books.post(
                books.leg(books.euro, "10", "0", voucher, transaction_currency="USD"),
                books.leg(books.income, "0", "10", voucher),
            ),
            (
                "GL posting refused: the transaction currency USD"
                " does not match the account currency EUR"
            ),
        ),
        (
            foreign_leg(books.euro, "10.005", "1", "10.01"),
            "GL posting refused: the transaction amount carries more decimals",
        ),
        (
            foreign_leg(books.euro, "10", "1.1", "12"),
            (
                "GL posting refused: the transaction amount 10 at rate 1.1"
                " does not convert to the base amount 12"
            ),
        ),
        # Postgres rounding: halves round away from zero (0.005 -> 0.01).
        (
            foreign_leg(books.cash, "0.005", "1", "0.01"),
            "GL posting refused: the transaction amount carries more decimals",
        ),
    ]
    for write, sentence in cases:
        _assert_ledger_refusal(await _refused(write), sentence)
    stored = await foreign_leg(books.euro, "10", "1.1", "11")
    assert len(stored) == 2


async def test_reversals_must_mirror_their_original(books: Books) -> None:
    voucher = uuid.uuid4()
    debit, credit = await books.post(
        books.leg(books.cash, "10", "0", voucher), books.leg(books.income, "0", "10", voucher)
    )

    elsewhere = uuid.uuid4()
    [other, _] = [
        row["id"]
        for row in await books.post(
            books.leg(books.cash, "10", "0", elsewhere),
            books.leg(books.income, "0", "10", elsewhere),
        )
    ]

    def reversal(original: dict[str, Any], account: UUID, debit: str, credit: str) -> dict:
        return books.leg(
            account, debit, credit, voucher, is_reversal=True, reversal_of=original["id"]
        )

    sentence = "GL posting refused: the reversal does not match its original"
    mismatches = [
        (reversal(debit, books.cash, "-9", "0"), reversal(credit, books.income, "0", "-9")),
        (reversal(credit, books.cash, "-10", "0"), reversal(debit, books.income, "0", "-10")),
        (
            books.leg(books.cash, "-10", "0", voucher, is_reversal=True, reversal_of=other),
            reversal(credit, books.income, "0", "-10"),
        ),
    ]
    for legs in mismatches:
        _assert_ledger_refusal(await _refused(books.post(*legs)), sentence)
    nothing = books.leg(books.cash, "-10", "0", voucher, is_reversal=True, reversal_of=uuid.uuid4())
    await _violates(
        "fk_gl_entry_reversal_of",
        books,
        books.post(nothing, reversal(credit, books.income, "0", "-10")),
    )
    # A disabled account still takes its reversal (history stays reversible).
    await books.conn.execute(
        "UPDATE accounting.account SET disabled = true WHERE tenant_id = $1 AND id = $2",
        books.tenant,
        books.cash,
    )
    stored = await books.post(
        reversal(debit, books.cash, "-10", "0"), reversal(credit, books.income, "0", "-10")
    )
    assert len(stored) == 2


async def test_only_the_closing_journal_on_the_year_end_skips_closed_periods(
    books: Books,
) -> None:
    december = await books.period(
        books.year, "2026-12", date(2026, 12, 1), date(2026, 12, 31), is_closed=True
    )
    assert december
    closing = uuid.uuid4()
    await books.conn.execute(
        "INSERT INTO accounting.journal_entry"
        " (id, tenant_id, name, posting_date, fiscal_year, is_closing_entry, owner_id)"
        " VALUES ($1, $2, $3, '2026-12-31', $4, true, $2)",
        closing,
        books.tenant,
        f"JE-CLOSE-{closing.hex[:6]}",
        books.year,
    )
    early = date(2026, 12, 30)
    refused = await _refused(
        books.post(
            books.leg(books.cash, "10", "0", closing, posting_date=early),
            books.leg(books.income, "0", "10", closing, posting_date=early),
        )
    )
    _assert_ledger_refusal(
        refused, "GL posting refused: posting date 2026-12-30 falls in a closed period"
    )
    year_end = date(2026, 12, 31)
    stored = await books.post(
        books.leg(books.cash, "10", "0", closing, posting_date=year_end),
        books.leg(books.income, "0", "10", closing, posting_date=year_end),
    )
    assert len(stored) == 2


# ---------------------------------------------------------------------------
# account_guards
# ---------------------------------------------------------------------------
async def test_account_guards_reject_reshaping_and_removing_history(books: Books) -> None:
    voucher = uuid.uuid4()
    await books.post(
        books.leg(books.cash, "10", "0", voucher), books.leg(books.income, "0", "10", voucher)
    )
    leaf_parent = await books.account("G-1300")
    # The foreign keys keep an account with postings, and one with children.
    for account, key in (
        (books.cash, "fk_gl_entry_account"),
        (books.group, "fk_account_parent_account"),
    ):
        await _violates(
            key, books, delete(books.conn, ACCOUNT_TABLE, account, tenant_id=books.tenant)
        )
    writes = [
        update(
            books.conn,
            ACCOUNT_TABLE,
            books.group,
            {"deleted_at": GONE},
            tenant_id=books.tenant,
        ),
        update(
            books.conn,
            ACCOUNT_TABLE,
            books.income,
            {"deleted_at": GONE},
            tenant_id=books.tenant,
        ),
        books.account("G-1310", parent_account=leaf_parent),
        update(books.conn, ACCOUNT_TABLE, books.cash, {"is_group": True}, tenant_id=books.tenant),
        update(
            books.conn,
            ACCOUNT_TABLE,
            books.cash,
            {"root_type": "Expense"},
            tenant_id=books.tenant,
        ),
    ]
    for write in writes:
        _assert_rejected(await _refused(write), "accounting.Account")
    survivors = await books.conn.fetchval(
        "SELECT count(*) FROM accounting.account"
        " WHERE tenant_id = $1 AND id = ANY($2::uuid[]) AND deleted_at IS NULL",
        books.tenant,
        [books.cash, books.group, books.income],
    )
    assert survivors == 3
    # Unposted accounts still reshape and move under a group.
    moved = await update(
        books.conn,
        ACCOUNT_TABLE,
        leaf_parent,
        {"parent_account": books.group, "root_type": "Liability"},
        tenant_id=books.tenant,
    )
    assert moved is not None
    assert moved["parent_account"] == books.group


async def test_deleting_a_posted_account_is_the_api_409(accounting_tenants: dict[str, Any]) -> None:
    """The entries link to the account: the resource API says so."""
    app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    cash = await create_doc(
        app,
        "accounting.Account",
        {"account_code": "AP-1", "account_name": "C", "root_type": "Asset"},
    )
    income = await create_doc(
        app,
        "accounting.Account",
        {"account_code": "AP-4", "account_name": "I", "root_type": "Income"},
    )
    entry = await create_doc(
        app,
        ENTRY,
        {
            "posting_date": "2026-03-01",
            "lines": [
                {"account": cash["id"], "debit": "5", "credit": "0"},
                {"account": income["id"], "debit": "0", "credit": "5"},
            ],
        },
    )
    submitted = await submit_entry(app, ENTRY, entry)
    assert submitted.status_code == 200, submitted.text
    deleted = await api_request(
        app,
        "DELETE",
        f"/api/v1/resource/accounting.Account/{cash['id']}",
        json={"version": cash["version"]},
    )
    assert deleted.status_code == 409, deleted.text
    assert "other records still link to it" in deleted.json()["detail"]


# ---------------------------------------------------------------------------
# fiscal years
# ---------------------------------------------------------------------------
async def test_fiscal_year_guards(books: Books) -> None:
    year = "accounting.FiscalYear"
    for write in (
        books.fiscal_year("FY-OVER", date(2026, 6, 1), date(2027, 5, 31)),
        books.fiscal_year("FY-LONG", date(2030, 1, 1), date(2031, 7, 4)),
        update(
            books.conn,
            FISCAL_YEAR_TABLE,
            books.closed_year,
            {"end_date": date(2027, 12, 30)},
            tenant_id=books.tenant,
        ),
    ):
        _assert_rejected(await _refused(write), year)
    await _violates(
        "fk_fiscal_period_fiscal_year",
        books,
        delete(books.conn, FISCAL_YEAR_TABLE, books.year, tenant_id=books.tenant),
    )
    # A year of exactly 548 days, a soft-deleted overlap and a period-less
    # year's delete all pass.
    assert await books.fiscal_year("FY-OK", date(2030, 1, 1), date(2031, 7, 3))
    removed = await books.fiscal_year(
        "FY-GONE", date(2026, 3, 1), date(2026, 4, 1), deleted_at=GONE
    )
    assert await delete(books.conn, FISCAL_YEAR_TABLE, removed, tenant_id=books.tenant)


async def test_overlapping_year_is_the_api_400(accounting_tenants: dict[str, Any]) -> None:
    app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    await create_doc(
        app,
        "accounting.FiscalYear",
        {"year_name": "FY-API-1", "start_date": "2033-01-01", "end_date": "2033-12-31"},
    )
    clash = await api_request(
        app,
        "POST",
        "/api/v1/resource/accounting.FiscalYear",
        json={"year_name": "FY-API-2", "start_date": "2033-06-01", "end_date": "2034-05-31"},
    )
    assert clash.status_code == 400, clash.text
    body = clash.json()
    assert body["type"] == "validation_error"
    assert body["errors"][0]["field"] == "body"
    assert body["errors"][0]["code"] == "invalid"


# ---------------------------------------------------------------------------
# fiscal periods
# ---------------------------------------------------------------------------
async def test_period_guards_and_dates(books: Books) -> None:
    period = "accounting.FiscalPeriod"
    gone = await books.fiscal_year("FY-GONE", date(2026, 1, 1), date(2026, 12, 31), deleted_at=GONE)
    for write in (
        # period_guards: closed periods keep their dates and stay.
        update(
            books.conn,
            FISCAL_PERIOD_TABLE,
            books.february,
            {"end_date": date(2026, 2, 27)},
            tenant_id=books.tenant,
        ),
        update(
            books.conn,
            FISCAL_PERIOD_TABLE,
            books.february,
            {"deleted_at": GONE},
            tenant_id=books.tenant,
        ),
        delete(books.conn, FISCAL_PERIOD_TABLE, books.february, tenant_id=books.tenant),
        # period_dates: inside a live year of the tenant, no overlap.
        books.period(gone, "2026-03", date(2026, 3, 1), date(2026, 3, 31)),
        books.period(books.year, "2027-01", date(2026, 12, 1), date(2027, 1, 31)),
        books.period(books.year, "2026-01b", date(2026, 1, 15), date(2026, 2, 14)),
        update(
            books.conn,
            FISCAL_PERIOD_TABLE,
            books.january,
            {"end_date": date(2026, 2, 5)},
            tenant_id=books.tenant,
        ),
    ):
        _assert_rejected(await _refused(write), period)
    march = await books.period(books.year, "2026-03", date(2026, 3, 1), date(2026, 3, 31))
    assert await delete(books.conn, FISCAL_PERIOD_TABLE, march, tenant_id=books.tenant)
    reopened = await update(
        books.conn,
        FISCAL_PERIOD_TABLE,
        books.february,
        {"is_closed": False},
        tenant_id=books.tenant,
    )
    assert reopened is not None


async def test_period_date_refusal_is_the_api_400(accounting_tenants: dict[str, Any]) -> None:
    app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    manager = app_for(accounting_tenants["users"]["manager"], ("Accounts Manager",))
    year = await create_doc(
        app,
        "accounting.FiscalYear",
        {"year_name": "FY-API-P", "start_date": "2035-01-01", "end_date": "2035-12-31"},
    )
    generated = await api_request(
        manager, "POST", f"/api/v1/accounting/periods/generate?fiscal_year={year['id']}"
    )
    assert generated.status_code == 200, generated.text
    periods = await api_request(
        app, "GET", "/api/v1/resource/accounting.FiscalPeriod?limit=100&order_by=start_date"
    )
    january = next(row for row in periods.json()["items"] if row["period_name"] == "2035-01")
    outside = await api_request(
        app,
        "PATCH",
        f"/api/v1/resource/accounting.FiscalPeriod/{january['id']}",
        json={"version": january["version"], "start_date": "2034-12-01"},
    )
    assert outside.status_code == 400, outside.text
    body = outside.json()
    assert body["errors"][0]["field"] == "body"
    assert body["errors"][0]["code"] == "invalid"


async def test_overlapping_periods_serialize_on_their_year(
    accounting_tenants: dict[str, Any],
) -> None:
    """Two transactions adding overlapping periods to one year: one wins."""
    tenant = accounting_tenants["tenant_id"]
    first, second = await asyncpg.connect(ADMIN_DSN), await asyncpg.connect(ADMIN_DSN)
    watcher = await asyncpg.connect(ADMIN_DSN)
    try:
        seed = Books(first, tenant, tenant, *[uuid.uuid4()] * 10)
        year = await seed.fiscal_year("FY-RACE-P", date(2045, 1, 1), date(2045, 12, 31))
        first_tx, second_tx = first.transaction(), second.transaction()
        await first_tx.start()
        await seed.period(year, "2045-01", date(2045, 1, 1), date(2045, 1, 31))
        rival = Books(second, tenant, tenant, *[uuid.uuid4()] * 10)

        async def overlapping() -> None:
            await second_tx.start()
            await rival.period(year, "2045-01b", date(2045, 1, 20), date(2045, 2, 10))
            await second_tx.commit()

        waiter = await second.fetchval("SELECT pg_backend_pid()")
        task = asyncio.ensure_future(overlapping())
        for _ in range(200):
            blocked = await watcher.fetchval(
                "SELECT count(*) FROM pg_stat_activity WHERE pid = $1 AND wait_event_type = 'Lock'",
                waiter,
            )
            if blocked:
                break
            await asyncio.sleep(0.05)
        else:
            raise AssertionError("the second period writer never waited for the year lock")
        await first_tx.commit()
        with pytest.raises(errors.ValidationError):
            await task
        await second_tx.rollback()
        names = await watcher.fetch(
            "SELECT period_name FROM accounting.fiscal_period"
            " WHERE tenant_id = $1 AND fiscal_year = $2",
            tenant,
            year,
        )
        assert [row["period_name"] for row in names] == ["2045-01"]
    finally:
        await first.close()
        await second.close()
        await watcher.close()


async def test_a_period_does_not_wait_for_another_ones_foreign_key(
    accounting_tenants: dict[str, Any],
) -> None:
    """Two periods written at once must not deadlock on their year.

    The other, still open, period's foreign key holds ``KEY SHARE`` on the
    year; the date check must lock the year without waiting for it.
    """
    tenant = accounting_tenants["tenant_id"]
    other, conn = await asyncpg.connect(ADMIN_DSN), await asyncpg.connect(ADMIN_DSN)
    try:
        seed = Books(conn, tenant, tenant, *[uuid.uuid4()] * 10)
        year = await seed.fiscal_year("FY-KEY-SHARE", date(2046, 1, 1), date(2046, 12, 31))
        async with other.transaction(), conn.transaction():
            await other.fetch(
                "SELECT 1 FROM accounting.fiscal_year WHERE id = $1 FOR KEY SHARE", year
            )
            await conn.execute("SET LOCAL lock_timeout = '2s'")
            assert await seed.period(year, "2046-01", date(2046, 1, 1), date(2046, 1, 31))
    finally:
        await other.close()
        await conn.close()
