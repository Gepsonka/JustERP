---
title: Invoicing
sidebar_position: 5
---

The Invoicing module (`invoicing`, version 0.1.0) turns what you sold
and what you bought into accounting documents: **Sales Invoices** bill
customers, **Purchase Invoices** record what suppliers bill you, and
submitting either posts a balanced voucher to the general ledger. When
enabled, an **Accounting** section gains Sales Invoices, Purchase
Invoices and Invoice Settings.

Record names are assigned automatically (`SINV-2026-00001`,
`PINV-2026-00001`).

## Sales invoices

A sales invoice has a customer, a posting date and an optional due
date, a currency and its exchange rate, item lines and the server-side
totals. Each line carries an item name (free text, plus an optional
item id), a quantity, a rate and a tax rate; its amount is
`quantity × rate`, rounded with the currency's own places. The
document total is the sum of those lines, plus the tax each line
contributes at its own rate. Amounts are always computed by the server
— a value a client sends in `amount`, `subtotal`, `tax_total` or
`grand_total` never survives a save.

Create a sales invoice in either of two ways:

- **Manually** — type the item names, quantities, rates and tax rates.
  This works in every build, including one without CRM, Sales or
  Inventory: the party and items are plain data, exactly like the
  ledger's party fields.
- **From a submitted Sales Order or Delivery Note** — open the source
  document and choose **Create Sales Invoice**. The dialog asks for the
  invoice date, an optional due date and an optional exchange rate; the
  invoice starts as a draft with the party, items and quantities
  prefilled. Only the quantities that are not invoiced yet are billed:
  a partially delivered order can be invoiced in pieces, and invoicing
  the order first also closes the matching delivery quantities.

Nothing is invoiced twice. Every invoice line that names a source line
counts against that line's quantity (drafts allocate too; a cancelled
invoice gives its quantities back). A source line that is fully billed
is skipped, a fully billed document answers **409**, and submitting a
draft that would bill more than the source allows is refused with a
clear error — the submit path locks the source lines, so two billing
clerks cannot both overshoot from two screens.

A purchase invoice works the same way, with a supplier and **Create
Purchase Invoice** on a submitted Purchase Order or Purchase Receipt.
Purchase invoices debit the configured expense account; stock
valuation is not part of this release, so a stock item and a service
post the same way (use a stock-in-hand or expense account in Invoice
Settings to match your accounting policy).

## Posting, statuses and cancelling

Drafts are editable and deletable by their owner (or an Invoicing
Manager). **Submit** posts one balanced general-ledger voucher and
freezes the invoice; **Cancel** appends reversing entries and never
edits history. The status moves with the lifecycle: `Draft` on create,
`Unpaid` on submit, then `Partially Paid` and `Paid` as the
[Payments](../modules/payments.md) module settles the outstanding
amount, and `Cancelled` on cancel. An invoice with allocated payments
cannot be cancelled until those payments are cancelled.

Submitting refuses with a clear error when the books are not ready:
a missing posting account, an unknown currency, a foreign invoice with
no exchange rate, a date in a closed fiscal period, an over-billed
source line, or an invoice whose total rounds to zero in the base
currency. Nothing posts when the submit fails. Cancelling an invoice
of a closed period is refused — reopen the period first — like the
manual Journal Entry.

Cancelled invoices can be **amended**: the new draft copies the fields and
rows, starts as `Draft`, recomputes its totals and posts its own voucher when
submitted. It keeps the currency and exchange rate. If the tenant's base
currency has changed since, the old rate no longer applies: the rate comes
from **Currency Rate** again, and without one the amendment is refused until
you add it.

## Multi-currency

Choose the invoice currency with the **Currency** field. When it is
the tenant's base currency (Invoice Settings, else the company's) the rate is
`1`. For a foreign currency the rate is taken from the **Currency
Rate** history at the posting date (with Master data enabled), stored
on the document to six decimals, and can be overridden on the invoice.
That rate converts every posting to the base currency; the party leg
also records the original currency, amount and rate, so the ledger
shows both sides of the transaction. Currency amounts follow the
currency's own decimal places (JPY has none, KWD three), while the
ledger's base legs always carry two.

## Tax

Tax is calculated by the tenant's active tax provider. With no country
pack selected, each line's own **Tax rate %** is used and the tax total
is the sum of the rounded per-line taxes. Enable the [Hungary VAT
pack](../modules/tax-hu.md) and choose it under **Accounting → Tax
Settings** to use Hungarian categories and validity-dated rates
instead.

The invoice form shows the server-computed **Tax breakdown** table
(one row per tax code, with the taxable base, tax amount and any
exemption reason). Submitting posts exactly those rows; a submitted
invoice keeps them forever. A line with no tax rate uses the provider's
category rules; a saved `0` on a line without a category (the old
default from before country packs) is treated as no override, while an
explicit zero override with a category still stores zero. Choose the
provider and its accounts in [Tax settings](../administration/tax.md).

## Settings and roles

Invoice Settings holds the base currency, which [cannot change once something
is posted](../administration/invoicing.md#choosing-the-base-currency), and the
default accounts for receivables, income, tax payable, payables, expenses and
tax receivable. Every account is optional: an empty field falls back to the
seeded chart's account types and the submit refuses only when neither
exists. The **Register payment** action on a submitted invoice opens the
[Payments](../modules/payments.md) dialog and settles it without leaving
the invoice. See [Invoicing
administration](../administration/invoicing.md) for the fallback table,
the roles and the checks the ledger applies.
