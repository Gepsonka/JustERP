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

The party legs carry the transaction currency, amount and rate when the
payment currency differs from the base; counter-legs are base amounts.
The base total is distributed across allocations in whole cents by
largest remainder, so the voucher always balances. The receivable or
payable account is read from the invoice's original ledger party entry,
not re-resolved from current settings, so a later settings change cannot
misdirect a settlement.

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

Allocation validation runs twice: the `payments.check_payment_allocation`
trigger refuses an amount above the payment, above the invoice
outstanding, a missing/foreign invoice, a draft/cancelled invoice and a
currency mismatch; the submit path re-checks under `FOR UPDATE` locks on
the invoice rows in id order, so two concurrent payments cannot both
consume the same remainder. `asyncio.gather` tests prove one wins and one
is refused, and a held invoice lock makes the other submit wait.

## Bank statements and matching

A statement is a batch with one stable `source_hash` per bank account;
re-importing the same file returns it instead of duplicating rows. Lines
carry a fingerprint over their canonical fields plus a per-file
occurrence counter, so identical transactions stay distinct while a
retry reproduces the same hashes. `erp_payments.imports.parse_statement_csv`
is the parser seam: a future MT940/CAMT.053/OFX parser returns the same
`ParsedStatement` shape.

The suggestion score is deliberately small and documented in
`erp_payments.matching.match_score`: direction and remaining amount are
hard requirements, exact amount 60 / partial 45, shared non-empty
reference 25, and date proximity up to 15 (minus two per day, zero after
seven days). Matching locks the line and the payment row, caps the sum
of matched lines at the payment amount, and locks the line once matched
(a database trigger allows only the un-match update). Reconciliation
compares the accounting balance service's bank-account balance with the
statement closing balance.

## Permissions and tests

`modules/payments/metadata/permissions.yaml` defines Payments Manager,
Payments User and Bank Reconciliation; Tenant Admin holds everything.
Payment staff also need the accounting/invoicing read roles for account
and invoice pickers. Every table has forced RLS and no client grants;
`payments_*` tests prove tenant isolation with the other tenant's real
ids, the abuse paths (foreign/invalid/cancelled invoices, double submit,
stale drafts), JPY/KWD rounding, statement idempotency and matching
locks. `supabase/tests/048_payments_test.sql` proves the storage and
database guards.
