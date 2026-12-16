---
title: "Payments: what they post"
sidebar_position: 9
---

# Payments: what they post

The optional `payments` module (`modules/payments`) owns Payment
Entries, their invoice allocations, bank accounts and statements. It
hard-depends on Accounting and Invoicing and consumes two registry
services: `accounting.posting` for the voucher and `invoicing.invoices`
for the invoice outstanding amounts. It never imports the other
modules' Python packages and never writes their tables directly.

## The voucher

Submitting a payment builds one balanced voucher in the document's
transaction:

| Direction | Debit                                | Credit                                 |
| --------- | ------------------------------------ | -------------------------------------- |
| Receive   | Bank/cash account (payment total)    | Each invoice's receivable (allocation) |
| Receive   |                                      | Advance/clearing account (remainder)   |
| Pay       | Each invoice's payable (allocation)  | Bank/cash account (payment total)      |
| Pay       | Advance/clearing account (remainder) |                                        |

The party legs carry the transaction currency, amount and the invoice's
own rate when the payment currency differs from the base; counter-legs
are base amounts. The settled base amount is tracked per allocation
(`invoice_base_amount`), so a later payment at another rate posts only
the difference to the exchange gain/loss account and the party control
account's base balance reaches zero when the invoice is fully paid.
(For a base-currency invoice that party balance equals the transaction
outstanding; for a foreign invoice the outstanding stays in its currency
while the base control account nets to zero through the FX adjustment.) The base total is
distributed across allocations in whole cents by largest remainder, so
the voucher always balances. The receivable or payable account is read
from the invoice's original ledger party entry, not re-resolved from
current settings, so a later settings change cannot misdirect a
settlement. Payment accounts are restricted to `bank`/`cash`; advances
are Asset/Liability clearing leaves.

Cancelling appends reversals through `erp_core.ledger.reverse_entries`
and restores each invoice's outstanding amount in the same transaction.
A failed posting or a closed period rolls both back together.

## Outstanding invariant

For every submitted invoice:

```
grand_total = outstanding_amount + sum(submitted payment allocations)
```

`outstanding_amount` is server-managed and `allow_on_submit`; the
invoicing service (`InvoiceService.apply_allocations`) writes it and
moves the status `Unpaid` -> `Partially Paid` -> `Paid`. Cancelling a
payment moves it back; cancelling an invoice is refused while any
allocation remains. The invoice table's CHECK keeps outstanding between
zero and the grand total, and the ledger party account's net postings
equal the outstanding amount.

Allocation validation runs twice: the module's allocation write hook
(`erp_payments.guards.check_payment_allocation`, an after-write hook on
`payments.payment_allocation`) refuses an amount above the payment,
above the invoice outstanding, a missing/foreign invoice, a
draft/cancelled invoice and a currency mismatch for every write; it
locks the payment rows `FOR UPDATE` before summing, and reads the
invoices through the `invoicing.invoices` service. The submit path
re-checks under `FOR UPDATE` locks on the invoice rows in id order, so
two concurrent payments cannot both consume the same remainder. `asyncio.gather` tests prove one wins and one
is refused, and a held invoice lock makes the other submit wait.

## Bank statements and matching

A statement is a batch with one stable `source_hash` per bank account,
normalized for line endings; re-importing the same file returns it
instead of duplicating rows. Lines carry a fingerprint over bank account,
date, description, amount, reference and a per-file occurrence counter
(never the statement id), so overlapping re-exports skip what was already
imported while identical transactions stay distinct. Imports are capped
at 1,000 rows and 2 MB. `erp_payments.imports.parse_statement_csv` is the
parser seam: a future MT940/CAMT.053/OFX parser returns the same
`ParsedStatement` shape, with explicit decimal/thousands separators and
currency-place validation.

The suggestion score is deliberately small and documented in
`erp_payments.matching.match_score`: direction, remaining amount and a
seven-day date window are hard requirements; exact amount scores 60 /
partial 45, a shared non-empty reference 25, and date proximity up to 15
(minus two per day). The constants are named in code. Matching locks the
payment row first and then the line (the same order cancellation uses),
caps the sum of matched lines at the payment amount, and locks the line
once matched (the module's write hook allows only the un-match update). A
matched payment cannot be cancelled until its line is un-matched.
Reconciliation reports the accounting balance as of the statement
closing date, converted to the bank currency with its places, and says
when the ledger or rate is unavailable. `create-payment` now submits and
matches the new payment, storing the party supplied by the caller or the
line description.

## Permissions and tests

The invoicing seam documents each method's contract: `lock_invoices`
locks rows in id order, `party_ledger` returns the original party account
and base amount, `base_currency`/`currency_info`/`quote_rate` expose the
currency rules, and `apply_allocations` maintains outstanding/status.
Trigger messages intended for users are prefixed `[user-facing] `; the
API surfaces only those, while every other `RAISE EXCEPTION` message
keeps the generic database-rejection text so platform internals and
tenant ids never leak. `modules/payments/metadata/permissions.yaml`
defines Payments Manager, Payments User and Bank Reconciliation; Tenant
Admin holds everything.
Payment staff also need the accounting/invoicing read roles for account
and invoice pickers. Every query is tenant-scoped and no table has client grants;
`payments_*` tests prove tenant isolation with the other tenant's real
ids, the abuse paths (foreign/invalid/cancelled invoices, double submit,
stale drafts), JPY/KWD rounding, statement idempotency and matching
locks. `db/tests/048_payments_test.sql` proves the storage and
database guards.
