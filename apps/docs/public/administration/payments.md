---
title: Payments
sidebar_position: 9
---

How to configure the Payments module (`payments`): the advance account,
bank accounts, importer expectations and the roles that may move money.
The [user guide](../modules/payments.md) covers recording and
reconciling payments.

## Advance / clearing account

Open **Accounting → Payment Settings** and choose the account that holds
the unallocated part of a payment — a customer advance, supplier advance
or clearing account. Payments without a remainder never need it; a
payment with a remainder refuses to submit with the field named when the
setting is empty. The account must be a live, enabled leaf.

## Bank accounts

Create one **Bank Account** per real bank or cash account and link it to
the chart account the ledger posts to. Its currency must match the
payments and statements that use it. Imported statements and the
reconciliation GL balance use that link.

## Statement import

The importer accepts CSV with a header row and an explicit mapping from
canonical names (`date`, `description`, `amount`, optional `reference`)
to the file's columns. Amounts are signed (deposit positive, withdrawal
negative); parentheses are accepted for negatives, as are thousands
separators. The default date format is `YYYY-MM-DD`; another `strptime`
format can be supplied.

Imports are idempotent per bank account and file hash. Re-importing the
same file returns the existing statement and never duplicates lines;
identical transactions inside one file stay distinct through their
occurrence fingerprint. Correct a statement by un-matching its lines
first, then editing or deleting the unmatched rows.

## Closed periods and accounts

Payments post through the same fiscal calendar as invoices and journal
entries. A payment dated in a closed period, or its cancellation, is
refused until the period is reopened. The payment account and the
advance account must be enabled leaf accounts; the party account is
taken from the invoice's own ledger posting, so a payment always settles
the account the invoice debited.

## Roles

| Role                | Use it for                                           |
| ------------------- | ---------------------------------------------------- |
| Payments Manager    | Full payment and bank setup, submit and cancel       |
| Payments User       | Day-to-day recording and submitting; own drafts only |
| Bank Reconciliation | Statement import and matching, read-only on payments |
| Tenant Admin        | Everything                                           |

Grant payment staff the accounting and invoicing **read** roles too
(`Accounts User`, `Invoicing User`): the payment account picker and the
invoice register action use those permissions. Nobody edits a submitted
payment or a matched statement line; corrections are cancellations and
un-matches, both audited.

**Audit.** Payment entries, allocations, bank accounts, statements and
lines carry the platform audit trigger. The ledger keeps the payment as
its voucher; cancelling appends reversals that link the originals.
