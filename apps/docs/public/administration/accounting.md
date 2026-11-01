---
title: Accounting
---

Fiscal years, periods and the close procedure for the Accounting module
(`accounting`). Tenant admins manage years and periods from the
**Accounting** section (Fiscal Years, Periods); closing and reopening
need the Accounts Manager role.

## Fiscal years

One row per accounting year: a name (`FY-2026`, the business key), a
start and an end date. Years of one tenant never overlap — the database
refuses an overlapping range whatever writes it. Create the year first,
then generate its twelve monthly periods (**Periods → Generate**): the
generator is idempotent, so re-running after editing a period never
clobbers it.

## Periods and closing

Each period carries its own open/closed flag. Close periods in calendar
order — the close refuses while any earlier period of the same year is
still open. A closed period freezes its dates: postings dated inside it
are refused at the database level (reopen the period or post into an
open one). A nightly job tops up missing months and warns about periods
ending within seven days.

Year-end close, in order:

1. Close every period of the year (oldest first).
2. **Fiscal Years → Close**, naming the retained-earnings account
   (the seeded chart ships `3200 · Retained Earnings`). This submits one
   closing Journal Entry — every Income and Expense balance to zero,
   offset against retained earnings — and stamps the year closed with
   who closed it and when. A year with no income/expense postings closes
   with no journal.
3. To undo, **Reopen** the year (optionally cancelling its closing
   journal too, which appends reversals — history is never deleted).

Only the year-end closing journal may post into its closed year; every
other voucher into closed dates stays refused.

## Roles

| Role             | Chart & entries                                    | Periods & years       | Ledger & balances |
| ---------------- | -------------------------------------------------- | --------------------- | ----------------- |
| Tenant Admin     | Full control                                       | Create, close, reopen | Read only         |
| Accounts Manager | Full control, including closing and reopening      | Create, close, reopen | Read only         |
| Accounts User    | Read everything; create and submit journal entries | Read only             | Read only         |

Nobody can edit the general ledger or the balance cache — not even
managers. Balances rebuild from the ledger by the nightly rebuild job;
suspected drift is repaired by re-running it, never by edits.
