---
title: Accounting
---

Fiscal years, periods and the close procedure for the Accounting module
(`accounting`). Tenant admins manage years and periods from the
**Accounting** section (Fiscal Years, Periods); closing and reopening
need the Accounts Manager role.

## Fiscal years

One row per accounting year: a name (`FY-2026`, the business key), a
start and an end date (the end on or after the start, at most ~18
months apart so a typo cannot generate a thousand periods). Years of
one tenant never overlap — the database refuses an overlapping range
whatever writes it, even from two simultaneous transactions. Create
the year first, then generate its twelve monthly periods (the
**Generate periods** button on the year form): the generator is
idempotent, so re-running after editing a period never clobbers it.
Period closing state changes only through the close/reopen buttons —
the flag is read-only, periods cannot be created or deleted through
the generic API, and the database refuses deleting closed periods,
editing their dates, or deleting a year that still has periods.

## Periods and closing

Each period carries its own open/closed flag. Close periods in calendar
order across the whole tenant — the close refuses while any earlier
period (of any year) is still open. A closed period freezes its dates:
postings dated inside it are refused at the database level (reopen the
period or post into an open one), including reversals — cancelling an
old voucher after its period closed requires reopening first. A
nightly job tops up missing months and warns about periods ending
within seven days.

Year-end close, in order:

1. Close every period of the year (oldest first, after every earlier
   year is closed).
2. **Close** on the year form, naming the retained-earnings account
   (the seeded chart ships `3200 · Retained Earnings`): it must be an
   enabled Equity leaf. This submits one closing Journal Entry — every
   Income and Expense balance of the year's dates to zero, offset
   against retained earnings — and stamps the year closed with who
   closed it and when. A year with no income/expense postings closes
   with no journal, and a year with no periods cannot close at all.
3. To undo, **Reopen** the year (optionally cancelling its closing
   journal too, which appends reversals — history is never deleted).

Only the year-end closing journal, posted exactly on the year's end
date, may post into its closed year; every other voucher into closed
dates stays refused. The year form's closing panel reads its state
from the year-status endpoint (generic reads omit read-only fields),
and concurrent closes serialize on the year row — a double close posts
exactly one journal.

## Roles

| Role             | Chart & entries                                    | Periods & years       | Ledger, balances & statements |
| ---------------- | -------------------------------------------------- | --------------------- | ----------------------------- |
| Tenant Admin     | Full control                                       | Create, close, reopen | Read only                     |
| Accounts Manager | Full control, including closing and reopening      | Create, close, reopen | Read only                     |
| Accounts User    | Read everything; create and submit journal entries | Read only             | Read only                     |

Nobody can edit the general ledger or the balance cache — not even
managers. Balances rebuild from the ledger by the nightly rebuild job;
suspected drift is repaired by re-running it, never by edits.

## Statements and who can see them

The financial statements (Trial Balance, Profit and Loss, Balance
Sheet) and their drill-down are reads of the general ledger, so every
route requires the `accounting.GLEntry` **read** permission — the same
grant that opens the General Ledger list. A role that may see account
balances but not ledger entries gets no statements and no drill-down:
the rows behind a statement line would otherwise leak ledger detail.
All three built-in accounting roles have it; a custom role needs it
explicitly. The CSV downloads use the same tenant-scoped queries as the
pages, and need the **export** right on `accounting.GLEntry` as well: Tenant
Admin and Accounts Manager have it, Accounts User does not and sees no
**Export CSV** button.

The module declares the `accounting.statements` feature, so another
module can gate statement reads through `ctx.features.available(...)`
and call the same service the pages use (`accounting.posting`); it
degrades to skipping when the module is absent. Statements also declare
`invoicing.invoices` as a soft `uses` feature: with Invoicing enabled
the amounts carry the base-currency symbol from Invoice Settings,
without it they show the same two-place ledger amounts without a symbol.
There is no separate "statements administrator": whoever may read the
ledger may read the statements, and every statement query is scoped to
your tenant like the ledger itself.

Statements cover the whole posting history by date, not just closed
periods. Draft journal entries never reach the ledger; cancelled
documents append reversals, so they net out of every statement. The
balance sheet's current-year-earnings line is computed from the
unclosed income/expense balances, which is why closing a year does not
change the sheet's totals.
