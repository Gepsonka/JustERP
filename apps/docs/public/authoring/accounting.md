---
title: "Posting to the general ledger"
sidebar_position: 7
---

# Posting to the general ledger

Other modules never write the ledger tables directly. They validate
their voucher, then post it through the `accounting.posting` service —
the same service the module's own routes use, so the API and every
consumer can never disagree about a balance. Sales and purchase
invoices already arrive through it (see [Invoicing: what it
posts](./invoicing.md)); payments follow.

## The contract

Resolve the service through the registry and degrade when the module
is absent (`ARCHITECTURE.md` §9.12) — never `import erp_accounting`,
which fails wherever the optional module is not installed. Lines are
plain mappings, so the call site stays import-free:

```python
from decimal import Decimal

service = ctx.services.optional("accounting.posting")
if service is None:
    # Accounting is not enabled for this tenant: skip posting and
    # leave the document unposted instead of failing it.
    return
await service.post_voucher(
    connection,
    tenant_id=tenant_id,
    voucher_type="sales.SalesInvoice",  # your entity key
    voucher_id=invoice_id,  # your document id
    posting_date=invoice_date,
    lines=[
        {"account": str(receivable_id), "debit": "100", "credit": "0"},
        {"account": str(sales_id), "debit": "0", "credit": "100"},
    ],
)
```

Line keys mirror the `GLVoucherLine` dataclass (`account` or
`account_id`, `debit`/`credit` as Decimal, str or int — never float —
plus the optional `transaction_currency`/`transaction_amount`/
`exchange_rate`/`party_type`/`party`/`remarks`); amounts arrive
coerced and validated exactly like dataclass legs. Reads return frozen
dataclasses (`TrialBalanceRow` with `account`, codes, names and Decimal
legs; `get_balance`/`get_subtree_balance` return Decimal nets).

Rules, enforced in the service and re-checked by the module's write
hooks on `accounting.gl_entry` for every writer (`erp_accounting.guards`,
issue #359):

- Every line names a live, enabled **leaf** account with exactly one of
  `debit` / `credit` non-zero (both finite, non-negative, exact
  decimals). At most 1000 lines per voucher.
- Amounts fit their currency's decimal places (from
  `masterdata.currency` when enabled, else 2) and stay below 1e16 with
  at most 4 decimals; the API serializes them with `format(d, 'f')`,
  never exponent notation.
- The voucher balances: total debits equal total credits. A partially
  posted or unbalanced voucher **never lands** — the
  `gl_voucher_balanced` write hook refuses it whatever code posted the
  rows.
- The posting date must fall in an open period of a configured fiscal
  year (closed periods and years refuse in the posting guard hook, and
  postings outside every year are refused once any year exists).
- Money is `numeric`, never float; amounts cross the API as strings.
  When the money moved in another currency than base, set
  `transaction_currency` (ISO code), `transaction_amount` and
  `exchange_rate` alongside the base-currency legs.

Per-currency balance rule: the voucher balances in base currency, and
in addition every foreign-currency leg must convert to its base leg
within one smallest unit — `round(abs(base − round(amount × rate,
places)), places) = 0` — and its currency must match the account's
currency when the account names one. The posting guard hook holds the
same rule, resolving places through the `masterdata.currency` service
when present (else 2).

Gate on the feature and degrade when it is absent (`ARCHITECTURE.md`
§9.12): declare a `uses` entry for `accounting.posting` with a `skip`
fallback, and check `await ctx.features.available("accounting.posting")`
before calling — without the module, skip posting instead of failing
the document.

### A document with nothing to post

`post_voucher` refuses a voucher without amounts. A document that is worth
zero skips it, but should still respect closed periods. Ask for that check
alone, on submit and on cancel:

```python
await service.check_posting_date(connection, tenant_id=tenant_id, posting_date=posting_date)
```

It raises the same `ValidationError` as `post_voucher` for a date in a
closed period or outside every fiscal year.

## Reading balances

```python
net = await service.get_balance(connection, tenant_id=tenant_id, account=account_id)
subtree = await service.get_subtree_balance(connection, tenant_id=tenant_id, account=group_id)
rows = await service.get_trial_balance(
    connection, tenant_id=tenant_id, as_of=end_date, fiscal_year_id=year_id
)
```

- `get_balance` answers from the balance cache (debit minus credit).
- `get_subtree_balance` sums an account and everything below it with
  the same recursive CTE the `descendant_of` filter compiles to.
- `get_trial_balance` sums posted entries (not the cache) so a period
  or as-of date filters exactly; its column totals always agree.

## Reading financial statements

The statements (issue #62) are ordinary service reads on the same
`accounting.posting` service, so a module that needs a P&L, balance
sheet or trial balance never queries `accounting.gl_entry` itself and
keeps degrading when accounting is absent:

```python
from datetime import date

service = ctx.services.optional("accounting.posting")
if service is None or not await ctx.features.available("accounting.statements"):
    # No accounting in this tenant/build: skip the report, never fail.
    return
periods = [{"label": "FY26", "start_date": date(2026, 1, 1), "end_date": date(2026, 12, 31)}]
profit = await service.get_profit_and_loss(connection, tenant_id=tenant_id, periods=periods)
sheet = await service.get_balance_sheet(
    connection,
    tenant_id=tenant_id,
    periods=[{"label": "As of 2026-12-31", "start_date": None, "end_date": date(2026, 12, 31)}],
)
trial = await service.get_trial_balance_statement(connection, tenant_id=tenant_id, periods=periods)
entries = await service.get_statement_drilldown(
    connection,
    tenant_id=tenant_id,
    account=sales_account,
    limit=50,
    offset=0,
    exclude_closing=True,  # statement lines show operating activity
)
```

Periods are plain mappings (`label`, `start_date`, `end_date` as dates or
ISO strings; one column per period) or the module's `StatementPeriod`
dataclass if you already have the package. A balance-sheet column has
`start_date=None` and is the cumulative position at `end_date`. Periods
are capped at twelve per request.

Sign conventions:

- **Trial balance**: each row has opening, movement and closing
  debit/credit per column. Opening and closing split the signed
  cumulative balance (`debit - credit`) into its sides; movement is the
  operating debit/credit sum inside the period and **excludes year-end
  closing journals**, while opening and closing balances include them.
  Group rows subtotal their subtree, and the report's totals are taken
  from the tree leaves, so both sides always agree.
- **Profit and loss**: income amounts are `credit - debit`, expense
  amounts `debit - credit` (both positive in normal use). Group rows
  subtotal their children; `net_profit` is income minus expense per
  column (negative is a loss).
- **Balance sheet**: assets are `debit - credit`, liabilities and equity
  `credit - debit`. `current_earnings` is the current fiscal year's
  unclosed income/expense result; `prior_unclosed_earnings` is the
  earlier unclosed years' result (both inside `total_equity`).
  `difference` is assets minus liabilities minus equity per column, and
  `balanced` is true when every column is zero. Closing a year moves the
  earnings into retained earnings without changing the totals.
- Every amount is a `Decimal` quantized to the ledger base scale of two
  places at the boundary. Foreign-currency postings are already
  converted to their base legs at posting; statements never revalue.

The drill-down includes the whole subtree of a group account and totals
the whole filtered set, not the page, so a statement line can be checked
exactly: `statement_amount` is the total in the account's normal
direction (debits for assets and expenses, credits for income,
liabilities and equity), and `net` is always `debit - credit`. Pass
`exclude_closing=True` for P&L and trial-balance movement lines; the
closing-journal link also excludes the reversals of a cancelled closing
journal, so a reopened year reads like an open one. CSV downloads are
plain `GET /api/v1/accounting/statements/<kind>/export` responses over the
same range; they need `export` on `accounting.GLEntry` besides `read`, and each
statement says in `can_export` whether the caller holds it. Their headers are fixed English field labels
and their cells are formula-neutralized for spreadsheets. The reporting
module's job-based exports are not needed for a statement-sized result.

Currency: statements always report the tenant's ledger base amounts at
the fixed two-place scale. The base-currency **code** comes from Invoice
Settings only while invoicing is enabled for the tenant; accounting
declares `invoicing.invoices` as a soft `uses` feature and returns no
currency code otherwise (the UI then shows plain two-place numbers).
This keeps the ledger owner independent of whether Invoicing is installed.

Performance and limits: one chart query plus one conditional-aggregation
query per statement regardless of the number of accounts, periods or
entries (the query count is tested for all three statements), over the existing
`(tenant_id, posting_date)` and `(tenant_id, account)` indexes. The
balance cache is deliberately never read — a past-dated statement must
report the ledger as it stood then, and only the entries can do that. A
drill-down page is capped at 500 rows (default 50), statements at twelve
columns, and the CSV responses at the same bounded result the page shows.

Cancelling a source document appends reversals through
`erp_core.ledger.reverse_entries` (idempotent) — never an `UPDATE`.
Balances are a cache: anything they hold, `ledger.rebuild_balances`
recomputes from the entries.
