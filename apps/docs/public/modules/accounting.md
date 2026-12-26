---
title: Accounting
sidebar_position: 4
---

The Accounting module (`accounting`, version 0.1.0) keeps the books:
the chart of accounts, manual journal entries, the append-only general
ledger behind them, and fiscal years with monthly open/close periods.
When enabled, an **Accounting** section appears in the sidebar with
Chart of Accounts, Journal Entries, General Ledger, Trial Balance,
Profit and Loss, Balance Sheet, Fiscal Years and Periods.

Record names are assigned automatically (`ACC-00001`, `JV-2026-00001`,
`FY-00001`, and so on).

## Chart of accounts

One tree of accounts, five roots — **Asset**, **Liability**, **Equity**,
**Income**, **Expense**. Every account has a code (unique, the business
key), a name, a root type, and an operational type (`cash`, `bank`,
`receivable`, `payable`, `stock`, `tax`, `depreciation`, `fixed_asset`,
or `none`). Accounts nest: groups (for example `1000 · Assets`) organise
the tree, and leaf accounts take the postings — groups never hold
postings, the database refuses them. An optional **Currency** code
(`USD`, …) marks accounts kept in a foreign currency, and **Disabled**
accounts take no new postings.

Enabling the module seeds a compact standard chart (groups `1000` to
`5000` with cash, bank, receivable, stock, payable, tax, capital,
retained earnings, sales and expense leaves). Rename it, extend it, or
replace it — the seed only fills codes that do not exist yet, so your
edits survive upgrades. Children always hang under a group account;
once an account has postings it keeps its shape (no deleting it, no
flipping group state or root type) — disable it instead of deleting
it.

## Journal entries

The manual voucher (`JV-2026-00001`, …): a posting date, remarks, and
the debit/credit lines. Each line names a leaf account with exactly one
side non-zero; the voucher as a whole must balance (total debits equal
total credits). Lines may also carry a transaction currency with its
amount and rate (when the money moved in another currency than base) and
a party (`Customer`, `Supplier`, … with its id).

Entries start as drafts: edit and delete freely (your own drafts, or
any draft if you are an Accounts Manager). **Submit** posts one
general-ledger row per line and freezes the document — an unbalanced
voucher, a voucher over 1000 lines, or a voucher dated outside every
fiscal year is refused with a clear error and posts nothing, and the
database itself rejects unbalanced commits, so the books can never hold
half a voucher. **Cancel** appends reversing entries (never edits) and
unfreezes nothing: amend the cancelled entry to try again. Cancelling
a voucher of a closed period is refused — reopen the period first —
but disabling an account never strands history: posted vouchers stay
reversible.

## General ledger and trial balance

The ledger is the append-only history of every posting and reversal,
for auditors. Entries are written only by submitting and cancelling
vouchers — never edited or deleted. The **Trial Balance** page sums
posted entries per account (optionally as of a date or for one fiscal
year); its debit and credit columns always agree, because unbalanced
vouchers cannot commit. Account balances shown elsewhere are a cache
rebuilt from the ledger — never stored anywhere else, so they are
always right.

## Financial statements

The **Trial Balance**, **Profit and Loss** and **Balance Sheet** pages
read the posted ledger directly — never the balance cache — so a
statement dated in the past reports the books as they stood then.
Choose a period with the **Period selection** picker — explicit
**From**/**To** dates, a fiscal year, a fiscal period, or a custom list
of columns (or a single **As of** date on the balance sheet) — and
optionally add a comparison column:
**Previous period** (the previous calendar month for a whole-month
period, otherwise the same-length range immediately before) or
**Previous year**. Every account row expands and collapses through the
account tree; groups subtotal their whole subtree at any depth, and an
account that only moved in one of the compared periods still appears
with a zero in the other column.

- **Trial balance** shows, per account, the opening balance, the
  period movement and the closing balance as debit/credit columns.
  Opening and closing are the signed cumulative balance split into its
  sides; the movement is the operating debit/credit sum inside the
  period and excludes year-end closing journals, while the opening and
  closing balances include them. The column totals always agree — an
  unbalanced voucher cannot commit.
- **Profit and loss** presents income as credit minus debit and
  expense as debit minus credit, grouped by the account tree, with
  income, expense and net profit (or loss) per period. A net loss is
  negative.
- **Balance sheet** presents assets as debit minus credit and
  liabilities/equity as credit minus debit. It adds the current fiscal
  year's unclosed result as **Current year earnings** and any earlier
  unclosed years as **Retained earnings (unclosed)** inside equity, so
  the sheet balances before a year close. After the close those lines
  are zero and retained earnings carries the same amount: the totals do
  not change. A **Balanced** badge confirms that assets equal
  liabilities plus equity, and the check shows any difference by column.

Click an account name (or press Enter on its row) to open the general
ledger entries behind that line: the account itself, or its whole
subtree for a group, over the same dates. The dialog pages through the
entries and links each voucher back to its source document; its debit,
credit and net totals cover the whole filtered set, not just the
visible page. **Print** renders the statement without the controls,
and **Export CSV**, shown to people who may export ledger entries,
downloads the same columns and totals.

Amounts are always in the ledger's base currency with the fixed ledger
scale of two decimals. The currency symbol appears when Invoicing is
enabled for the tenant (its Invoice Settings hold the base currency);
without Invoicing the same two-place amounts are shown without a
symbol. Foreign-currency postings (a JPY or KWD transaction, for
example) are converted to their base legs when they post, and the
statements sum those base legs exactly — no revaluation happens in a
statement.

Cash-flow statements, consolidation across companies and budgets are
future work; they are not part of this release.

Money is stored as exact decimals, never floats — `NaN` and infinities
are refused at the door and by the database — and amounts travel
through the API as plain fixed-point strings (never exponent
notation). Base legs carry the fixed ledger scale of 2 decimals;
transaction amounts fit their own currency's places from Master data
when that module is enabled (2 otherwise); everything stays below 1e16
(the database holds the outer bound of 4 decimals). A line in a
foreign currency carries its amount and rate alongside the base leg,
must convert to it within one base unit (converted half-up at base
scale), and must match the account's currency when the account names
one.

## Invoices and payments

The optional [Invoicing](./invoicing.md) and [Payments](./payments.md)
modules post their documents to this same ledger through the posting
service. Submitting an invoice debits or credits the party account;
submitting a payment settles it, and the invoice's outstanding amount
moves through `Partially Paid` to `Paid`. Both appear in the General
Ledger and the Trial Balance exactly like manual entries, and their
cancellations append reversals subject to the same closed-period rules.
The `accounting` distribution includes both modules.

## Closing

Periods close in calendar order across the whole tenant — every earlier period
closes first — and postings dated in a closed period are refused (the
database enforces it, not just the app). Closing a fiscal year posts one
closing Journal Entry (every Income and Expense balance to zero, offset
against the retained-earnings account you name) and marks the year
closed with who closed it and when. Reopening a period or a year is
explicit, limited to Accounts Managers, and recorded in the audit trail;
reopening a year optionally cancels its closing journal too (appending
reversals, never deleting history). See
[Accounting administration](../administration/accounting.md) for the
close procedure and the roles.
