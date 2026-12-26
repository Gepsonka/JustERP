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

The base currency is described in [the next section](#choosing-the-base-currency).
The Payments module reads it as the ledger base for payment postings; its
advance account is configured separately in [Payment
Settings](./payments.md).

## Choosing the base currency

The base currency is the currency your books are kept in: every amount in the
general ledger is stated in it. It is set once per tenant, in **Base currency**
on Invoice Settings, as an ISO-4217 code (three letters, stored uppercase) that
with Master data enabled must be an active currency. The ledger keeps two
decimals in it; a document's own currency drives the document's amounts.

**Choose it before the first posting.** Until then:

- you can change it as often as you like;
- an empty value means "no explicit choice": the enabled country pack's
  currency applies (chosen by the company's country), then `USD`;
- a draft invoice or payment in a foreign currency takes a new rate against the
  new base when you submit it. A rate typed against the old one is not used:
  if there is no Currency Rate for the new pair, enter the rate again;
- a **draft journal entry** keeps its amounts and rates as you typed them, so
  check it before you submit it.

**The first posting fixes it** (an invoice, a payment, a journal entry or any
other general ledger entry). The currency in force is written into Invoice
Settings, so changing the company's country or enabling a country pack no
longer moves it. From then on no change is accepted, from the form, the API, a
configuration apply or module code, also after the postings were cancelled.
Stock movements alone do not fix it: they carry quantities, not money. If
Accounting was used without Invoicing, enabling Invoicing fixes the currency
that was in force, so set the company's country (with its country pack) first.

**When a company really changes its currency**, the old books stay as they are
and the new currency starts new books:

1. Finish the old books: post what belongs to the period, close it and close
   the fiscal year. Keep this tenant for reporting and audits.
2. Set up a new tenant and choose the new base currency before anything is
   posted.
3. Enter the closing balances as an opening journal entry, converted at the
   rate your accountant or the law prescribes for the changeover.
4. Enter the open invoices again, so that they can be paid there.

**Invoices booked in another base currency** can exist in a tenant whose base
currency was changed before this was refused. They cannot be settled: clearing
them would mix two currencies in one account. Cancel such an invoice (cancel
its payments first) and enter it again; it is then booked in the current base.

## Exchange rates

Foreign invoices use the latest **Master data → Currency Rates** quote
on or before the posting date, in either direction
([the exact rule](../modules/masterdata.md#currency-rates)). Add a quote for the posting date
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

Invoices and their lines are audited by the platform, so every
create, edit and lifecycle action lands in the activity timeline and
the audit log. The ledger keeps the invoice as its voucher: posted
entries never disappear, and a cancellation appends reversals that
link the originals.
