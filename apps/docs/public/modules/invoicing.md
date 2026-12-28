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
item id), a quantity, a rate, a discount percent and a tax rate. The
server computes the rest, and every step is rounded with the currency's
own places:

- **Discount** is that percentage of `quantity × rate`.
- **Amount** is what is left after the discount, before tax.
- **Tax** is the line's tax on that amount, and **Applied tax rate %** the rate
  behind it, also when it came from a tax category or your country's default.
  **Reverse charge** says that the buyer accounts for the tax, so it is not in the
  total.

The document shows the subtotal before discounts, the discount total, the
tax total and the grand total. A value a client sends for any of these
never survives a save.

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

An invoice can name only an order, a delivery or a receipt that you may
read. For any other the answer is the same, whether it exists or not. A
draft that names one already can still be edited and submitted by somebody
who may not read it. If you make the invoice from a delivery or a receipt
and may not read its order, the invoice doesn't name the order; what it
bills counts against the order all the same.

With CRM enabled, choose the **Customer record** on a manual invoice: it
fills in the name, the address and the tax number ([the customer's
details](#the-customers-details)). An invoice from a Delivery Note or a
Purchase Receipt also takes the date of that document as its **Delivery
date** (**Receipt date** on a purchase invoice); on other invoices, enter it
yourself. A line keeps the unit of its item.

The invoice bills what its source says: the same rate, discount and tax
rate, and the same totals. Invoices for parts of an order add up to the
order exactly. Three units at 33.335 are 100.01 on the order, so the three
single invoices are 33.34, 33.33 and 33.34 rather than three times 33.34.
A line whose rate or discount you change on the invoice is billed as you
entered it. Purchase orders have no line discount, and neither do purchase
invoices.

Nothing is invoiced twice. Every invoice line that names a source line
counts against that line's quantity (drafts allocate too; a cancelled
invoice gives its quantities back). A source line that is fully billed
is skipped, a fully billed document answers **409**, and submitting a
draft that would bill more than the source allows is refused with a
clear error. When drafts take up the quantity, the message names them, so
you can submit or delete them; a draft you may not see is only counted as
another document. This also holds when several people press the button at the
same moment: one of them gets the draft, the others get the message.

### Free items and amounts below a cent

A free item (a 100 % discount or a price of zero) is billed like any other
line. The last piece of a line can be worth nothing too: two pieces for one
cent are 0.01 and 0.00. An invoice made of such lines alone has a total of
zero. You can submit it when every line bills an order, a delivery or a
receipt on that document's own terms: the same currency, price and discount.
If a delivery or a receipt has a price, that one counts, not the order's. It
posts nothing to the ledger, is
`Paid` at once, and closes the quantity it bills. Cancelling it opens the
quantity again.

Any other invoice with a total of zero is refused, because a price is
probably missing.

An invoice in a foreign currency can be worth something and still be less
than the smallest amount in your base currency: 1 HUF is 0.0025 USD. It is
refused too, because the ledger could not show what the customer owes. This
happens when only the last, cheap pieces of an order are left. Put them on
one invoice together with another line, so that the total is large enough.

A purchase invoice works the same way, with a supplier and **Create
Purchase Invoice** on a submitted Purchase Order or Purchase Receipt.
Purchase invoices debit the configured expense account; stock
valuation is not part of this release, so a stock item and a service
post the same way (use a stock-in-hand or expense account in Invoice
Settings to match your accounting policy).

## The customer's details

A sales invoice carries the customer's address and tax number itself. When you
choose a customer record, they are copied from CRM: the address of the kind
Billing, or the oldest one if there is none. You can change them on the draft.
Without CRM, type them in.

- **You typed an address yourself.** Then nothing is copied, not even the rest
  of the address. If the street, the postal code or the city is missing then, the
  draft says that the address is incomplete.
- **You choose another customer.** Everything of the old one goes: name,
  address and tax number. This also holds for the API and for imports: a request that
  changes only the customer record gets the new details, and one that
  changes only the name leaves the address and the tax number empty. Fields that
  the request leaves out are filled in.
- **You empty a field that was filled in.** It stays empty. In the API, send `null`
  for it.
- **The invoice gets the record of the customer it already names.** An address
  or tax number that you typed stays.
- **The name on the invoice is not the one of the record.** Then nothing is
  copied, and a hint tells you.
- **You may not see the customer or their addresses.** The fields stay empty,
  and a hint says so.
- **A part of the address is too long for an invoice**, such as a postal code of
  more than 20 characters. It is left out, and a hint names it. The same goes for
  the unit of an item with more than 50.

The address does not decide the tax; **Party country** does. When the two name
different countries, a hint tells you, but the tax stays as it is. While a party country
is set, the tax number can change the tax too, so it is not copied: a hint shows
the number and you decide.

On a purchase invoice, type in what the supplier's invoice says.

## What an invoice keeps

Submitting an invoice stores our own side on it as well:

- the [company's details](../administration/company.md): name, address, tax
  numbers, registration number and contact data; without a company, the name of the
  workspace,
- on a sales invoice, the bank account that invoices in this currency show
  ([Payments](../administration/payments.md#the-account-on-invoices)),
- on an invoice in a foreign currency, the tax in your base currency, by the
  invoice's rate and to the cent what the ledger has.

From then on nothing changes them: not a move of the company, not another bank
account, not a change of the customer record. An
[amended](#posting-statuses-and-cancelling) invoice keeps the customer's
details and gets our own as they are when you submit it.

Above a draft you see what is still missing, for example the company's address
or tax number. These are hints: you can submit without them.

## Posting, statuses and cancelling

Drafts are editable and deletable by their owner (or an Invoicing
Manager). The year of the posting date must be from 1990 up to ten years ahead, so
that a mistyped one is noticed. **Submit** posts one balanced general-ledger voucher and
freezes the invoice; **Cancel** appends reversing entries and never
edits history. The status moves with the lifecycle: `Draft` on create,
`Unpaid` on submit (`Paid` when the total is zero), then `Partially Paid` and `Paid` as the
[Payments](../modules/payments.md) module settles the outstanding
amount, and `Cancelled` on cancel. An invoice with allocated payments
cannot be cancelled until those payments are cancelled.

Submitting refuses with a clear error when the books are not ready:
a missing posting account, an unknown currency, a foreign invoice with
no exchange rate, a date in a closed fiscal period, an over-billed
source line, a total of zero [without a source that says
so](#free-items-and-amounts-below-a-cent), or a total that is [less than the
smallest amount in the base currency](#free-items-and-amounts-below-a-cent). Nothing posts when the submit fails. Cancelling an invoice
of a closed period is refused — reopen the period first — like the
manual Journal Entry.

Cancelled invoices can be **amended**: the new draft copies the fields and
rows, starts as `Draft`, recomputes its totals and posts its own voucher when
submitted. It keeps the currency and exchange rate. If the tenant's base
currency has changed since, the old rate no longer applies: the rate comes
from **Currency Rate** again, and without one the amendment is refused until
you add it.

## Printing

With [Printing](./printing.md) enabled, a sales invoice prints with the format
**Standard Sales Invoice**. It shows:

- your company as the seller, and the customer: name, address and tax numbers, each as
  far as the invoice has them,
- the dates of issue, of supply and of payment,
- the lines with quantity, unit, price, discount and tax rate,
- a table of the taxes, with the reason for 0 % where there is one, and the totals; with a
  discount also the net total, which is the sum of the net amounts of the lines,
- in a foreign currency, the exchange rate and the tax in your base currency,
- what is still due and your bank account, once the invoice is submitted.

A line under reverse charge says "Reverse charge" ("Fordított adózás" in Hungarian) in
place of the rate, because the rate is not charged.

If the invoice needs another page, the last line, the totals, the bank account and the
notes stay together there. Only long notes, of more than 10 lines or 1,000 characters, go
on over the pages.

A workspace that had its print formats before this layout keeps the old one. To get the new
one, open **Standard Sales Invoice** in a new workspace, copy its template, and paste it over the
template of the same format in yours.

An invoice prints what it stored when it was submitted, also years later: a new address,
bank account or name of your company or of the customer does not change it. The logo and
the colours are those of today. An invoice that is
[kept after an anonymization](../administration/compliance.md) prints as it was issued;
once the personal data is gone from it, the print shows `[redacted]` for the name and
of the customer's details only the country.

A purchase invoice has **Internal Purchase Invoice**, for your own files. It names your
company as the buyer.

A draft is marked `DRAFT`. It does not store your company's details yet, so it shows the
name of your workspace and no bank account. A cancelled invoice is marked `CANCELLED` and says that
it is no longer valid; it is not a credit note, which JustERP does not have yet.

:::caution Check what your country asks for
The standard format does not claim to be a complete invoice in any country. The form of
a draft tells you which of your company's and the customer's details are missing. Words
that only some companies need, such as those for cash accounting, self-billing or a margin
scheme, are not added for you: write them into the remarks or into the template
(**Administration / Print Formats**).
:::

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
