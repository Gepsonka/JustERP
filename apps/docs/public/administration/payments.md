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
setting is empty. The account must be a live, enabled Asset or Liability
clearing leaf. The **Exchange gain/loss account** holds the base
difference when a foreign invoice is paid at another rate; it must be an
Income or Expense leaf. Without it the payments module falls back only
to the **seeded** `5400 Exchange Gain/Loss` chart account (marked as a
system row, never a tenant-created account with the same code) and
refuses clearly when neither exists.

Payment accounts must be chart accounts of type `bank` or `cash`; a
receivable, income or expense account is refused with the field named.

## Bank accounts

Create one **Bank Account** per real bank or cash account and link it to
the chart account the ledger posts to. Its currency must match the
payments and statements that use it. Imported statements and the
reconciliation GL balance use that link.

### The account on invoices

Switch on **Shown on invoices** for the account that customers should pay to.
Sales invoices in its currency then show the bank, the account number, the
IBAN and the BIC. There can be one such account per currency, and it must be
active. An invoice stores the account when it is submitted, so a later change
only affects new invoices. Customers in other countries need the BIC (also
called SWIFT code) to pay.

Without such an account, or without the Payments module, invoices show no bank
account.

## Statement import

The importer accepts CSV with a header row and an explicit mapping from
canonical names (`date`, `description`, `amount`, optional `reference`)
to the file's columns. Amounts are signed (deposit positive, withdrawal
negative); parentheses are accepted for negatives. Decimal and thousands
separators are explicit (`.`/`,` default, or `,`/`.`/space for European
files), grouping is validated and any malformed or over-precise cell is
refused with its row number. The default date format is `YYYY-MM-DD`;
another `strptime` format can be supplied. Imports are capped at 1,000
rows and 2 MB.

Imports are idempotent per bank account and normalized file hash, and
line fingerprints are per bank account rather than per statement: a
re-export with overlapping dates skips what was already imported, while
identical transactions inside one file stay distinct through their
occurrence fingerprint. Correct a statement by un-matching its lines
first, then editing or deleting the unmatched rows. **Create payment**
from a line submits the payment and matches the line in one step; the
party can be supplied in the request and defaults to the line
description. When payments need approval, it creates a draft: match it with
the line after the approval. A line has one such payment at a time, amendments
included; cancel it before you create another.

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
lines are audited by the platform. The ledger keeps the payment as
its voucher; cancelling appends reversals that link the originals.
