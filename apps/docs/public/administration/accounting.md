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

| Role             | Chart & entries                                    | Periods & years       | Ledger & balances |
| ---------------- | -------------------------------------------------- | --------------------- | ----------------- |
| Tenant Admin     | Full control                                       | Create, close, reopen | Read only         |
| Accounts Manager | Full control, including closing and reopening      | Create, close, reopen | Read only         |
| Accounts User    | Read everything; create and submit journal entries | Read only             | Read only         |

Nobody can edit the general ledger or the balance cache — not even
managers. Balances rebuild from the ledger by the nightly rebuild job;
suspected drift is repaired by re-running it, never by edits.
