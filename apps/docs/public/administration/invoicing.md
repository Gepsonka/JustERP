---
title: Invoicing
sidebar_position: 8
---

How to configure the Invoicing module (`invoicing`): default accounts,
base currency, exchange rates and the roles that may bill. The
[user guide](../modules/invoicing.md) covers creating and submitting
invoices.

## Default accounts

Open **Accounting → Invoice Settings** (a per-tenant singleton). The
tenant admin, or an Invoicing Manager holding an accounting read role
to pick accounts, fills the posting defaults:

| Setting                | Used by           | Fallback when empty                            |
| ---------------------- | ----------------- | ---------------------------------------------- |
| Base currency          | Both              | Country pack currency, then `USD`              |
| Receivable account     | Sales invoices    | First enabled leaf with type `receivable`      |
| Income account         | Sales lines       | First enabled leaf with root type `Income`     |
| Tax payable account    | Sales tax         | First enabled leaf, type `tax`, root Liability |
| Payable account        | Purchase invoices | First enabled leaf with type `payable`         |
| Expense account        | Purchase lines    | First enabled leaf with root type `Expense`    |
| Tax receivable account | Purchase tax      | First enabled leaf, type `tax`, root Asset     |

A line may override the income/expense account, and an invoice may
override the tax account; those overrides must still be live, enabled
leaf accounts. A configured account that is a group, disabled or
deleted refuses the submit with the field named — an invoice never
posts to a guessed account, and it never posts at all when one side has
neither a setting nor a fallback.

When a tax country pack is active, its output/input VAT accounts take
precedence over these defaults, then the invoice's own tax account
override applies to the primary side. See [Tax
settings](./tax.md) for the provider selection, the Hungary pack's
accounts and the rate tables.

**Party accounts and currency.** The receivable/payable leg carries the
invoice currency, so a party account that names a currency only takes
invoices in that currency (a EUR receivable refuses a JPY invoice with
a clear message). The fallback prefers a leaf kept in the invoice
currency or in no specific currency. Leave the chart's party accounts
unqualified if you bill only in the base currency; keep one receivable
and payable per foreign currency you invoice in, and point Invoice
Settings at the base-currency ones.

The base currency is an ISO-4217 code (three letters, stored uppercase)
and, with Master data enabled, must be an active currency. Leave it
blank to mean “no explicit choice”: the enabled country pack’s currency
is used, then USD. A draft keeps its resolved base snapshot until the
tenant base, its currency or its posting date changes; when the base
changes, the exchange rate is re-resolved from Currency Rates rather than
keeping the old rate. The Payments
module reads it as the ledger base for payment postings; its advance
account is configured separately in [Payment
Settings](./payments.md). The general
ledger's base legs are always kept with two decimals; the transaction
currency's own places drive the invoice amounts. Change the base
currency only before the first posting in a new deployment: the ledger
does not re-value history.

## Historical tax rows

Invoices submitted before the tax engine's child tables existed keep
their ledger tax, but their document has no per-code breakdown. The
module's `0004_tax_backfill` migration adds one aggregate `legacy` tax
row per submitted or cancelled invoice with a positive tax total, using
the stored subtotal and tax total; it is idempotent and leaves existing
rows untouched. Drafts are not backfilled because their next save
recomputes them from the active provider. A cancelled historical invoice
therefore still reverses against the ledger exactly as before.

## Exchange rates

Foreign invoices use the latest **Master data → Currency Rates** quote
on or before the posting date, preferring the stored direction and
falling back to the inverse pair. Add a quote for the posting date
before submitting a foreign invoice; the invoice refuses at save time
when there is no quote and no document rate. A negotiated rate can be
entered on the invoice and wins over the quote (at most six decimals),
and it is what the ledger records.

## Closed periods

Invoices post through the same fiscal calendar as manual Journal
Entries. Closing a period or a fiscal year freezes it: submitting a
draft dated inside it, or cancelling an invoice dated inside it, is
refused until the period is reopened. The database enforces this even
for code that bypasses the API.

## Roles

Create these roles and assign them to billing staff:

| Role              | Reads                        | Writes                                                                   |
| ----------------- | ---------------------------- | ------------------------------------------------------------------------ |
| Tenant Admin      | Everything                   | Everything                                                               |
| Invoicing Manager | Invoices and settings        | Drafts (any owner), submit, cancel, settings                             |
| Invoicing User    | Invoices and settings        | Creates and submits invoices; edits only own drafts; no cancel or delete |
| Visitor (or none) | No invoice access by default | —                                                                        |

Naming an account on an invoice (the tax account or a line's
income/expense override) and picking settings accounts shows only
accounts the user may read, so a billing manager who should configure
accounts also holds an accounting role (`Accounts User` is enough to
read the chart, `Accounts Manager` to be comfortable). Posting itself
reads the chart through the module, so a clerk can submit an invoice
without an accounting role.

Nobody edits a submitted invoice or its lines: the lifecycle guard
freezes them, the status field is server-managed, and no invoicing role
can write the general ledger (its rows are read-only for every role —
corrections go through cancel and amend).

## Audit and history

Invoices and their lines carry the platform audit trigger, so every
create, edit and lifecycle action lands in the activity timeline and
the audit log. The ledger keeps the invoice as its voucher: posted
entries never disappear, and a cancellation appends reversals that
link the originals.
