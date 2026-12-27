---
title: "Invoicing: what it posts"
sidebar_position: 8
---

# Invoicing: what it posts

The optional `invoicing` module (`modules/invoicing`) owns Sales
Invoices and Purchase Invoices. It is a consumer of the accounting
posting contract described in [Posting to the general
ledger](./accounting.md): the module never imports `erp_accounting`,
never writes `accounting.gl_entry` directly, and refuses to submit when
the posting service or a needed account is missing. Accounting is a
**hard dependency** of the module (`module.yaml` `depends`): an invoice
is a voucher, so a build without the ledger cannot create one. Sales,
Purchasing, CRM, Inventory and Master data stay optional `uses`
features: the module falls back to two-decimal rounding and a
document-supplied exchange rate without Master data, and the
order/delivery conversions are simply unavailable without Sales or
Purchasing. Payments is optional too: without it an invoice shows no bank
account.

## The voucher

Submitting an invoice resolves every account, builds plain mapping legs
and calls the `accounting.posting` service once, in the document's
transaction. `voucher_type` is `invoicing.SalesInvoice` or
`invoicing.PurchaseInvoice`, `voucher_id` is the invoice id, and the
posting date is the invoice's posting date. Accounting's
`gl_voucher_balanced` write hook re-checks the voucher with the posted
rows, so a partially posted invoice never lands.

**Sales Invoice** (debit receivable; credit income and tax payable):

| Leg                     | Debit               | Credit          |
| ----------------------- | ------------------- | --------------- |
| Receivable account      | invoice grand total |                 |
| Income account per line |                     | line net amount |
| Tax account             |                     | tax total       |

**Purchase Invoice** (debit expense and tax receivable; credit payable):

| Leg                      | Debit           | Credit              |
| ------------------------ | --------------- | ------------------- |
| Payable account          |                 | invoice grand total |
| Expense account per line | line net amount |                     |
| Tax receivable account   | tax total       |                     |

A line's own `income_account`/`expense_account` and the invoice's
`tax_account` override the Invoice Settings defaults. Accounts resolve
in this order: the setting, then the first live enabled leaf of the
matching `account_type` (`receivable`, `payable`, `tax`) or `root_type`
(`Income`, `Expense`); none found is a 400 naming the setting and the
chart rule, raised before anything posts.

## Multi-currency

The party leg (debit receivable / credit payable) carries the
transaction currency, amount and six-decimal rate when the invoice
currency differs from the tenant's base currency; the income/expense
and tax legs are base amounts. The party leg's base amount is
`round(grand_total × rate, 2)` — exactly the conversion rule the
posting service re-checks. The remaining base total (grand total minus
tax) is distributed across the income/expense group accounts by largest
remainder in whole cents, so the legs always add up to the party leg
even when several lines round differently. Zero-cent legs are dropped,
and an invoice whose total converts to zero is refused.

The transaction amounts themselves follow the currency's own
`decimal_places` and `rounding` from `masterdata.currency` when that
module is enabled (2 places half-up otherwise). The exchange rate comes
from `masterdata.currency_rate` at the posting date (inverse pair
allowed), and a document rate wins when the tenant negotiated one.

## Tax

Every draft write calls the kernel tax engine (`erp_core.tax`) through
the `tax.engine` feature. The engine resolves the tenant's active
provider from `core.TaxSettings`, calls it with the line inputs, and
validates the returned breakdown before anything is stored. Without a
configured provider the built-in `simple` provider reproduces the old
behaviour exactly: each line's own percentage on its net amount,
rounded with the document currency's places.

A line that bills an order or a delivery on the same terms takes its
share of that line's amounts, tax included, so partial invoices add up to
the source (`erp_invoicing.shares`, on `erp_core.line_amounts`). The share
of the tax replaces the provider's figure only when the provider applied
the source's rate; the difference is at most rounding.

The module stores one child row per distinct tax code
(`SalesInvoiceTax` / `PurchaseInvoiceTax`): code, category, rate,
taxable base, tax amount, account, reverse-charge flag and exemption
reason. The invoice's read-only `tax_breakdown` field returns those
rows, and submitting posts the same rows, so the document and the
ledger cannot disagree. The posting debits/credits one tax leg per
charged row (one account per role); a reverse-charge purchase posts
both the input and the output side and leaves the supplier total
unchanged. A submitted invoice keeps its tax rows forever; rate or
provider changes never rewrite history. See [Writing a tax country
pack](./tax-engine.md) for the provider contract and [Hungary
VAT](../modules/tax-hu.md) for the first pack.

## Copied details

The `party_*` fields and `tax_number` belong to the draft. A changed
`customer_id` copies them from the `crm.customers` service
(`billing_details`), which reads the customer and the address with the caller's
rights. `erp_invoicing.buyer` has the rules, on
[`ctx.sent_fields`](../extensions/lifecycle-hooks.md): what a request states
wins, and details of another customer that it does not name are emptied.
`party_address_country` is only printed. The tax uses `party_country`, which is
never filled in.

The `company_*` fields are read-only and written in the submit transaction by
`erp_invoicing.company_copy`: the company from `erp_core.countries.company_details`, the
bank account from the `payments.invoice_accounts` service (optional). The
submit also stores `base_tax_total` and, per tax row, `base_tax_amount` when the
currency is not the base currency. They come from the same cents as the ledger
legs, so do not convert the tax again.

`GET /api/v1/invoicing/sales-invoices/{id}/hints` lists what a draft lacks, and
`GET /api/v1/invoicing/customers/{id}/billing-details` what a customer fills in.
Both serve the form and are closed to service accounts. An invoice that an
account creates is filled by the same rules, as far as its scopes let it read
the customer and the address.

## Billed quantities

Invoice lines may name the source order/delivery (sales) or
order/receipt (purchasing) line they bill. Every save checks that such a
line belongs to the order, delivery or receipt of the invoice, or that the
user may read it if the invoice names none
([`line_of`](./definition.md#line-of-another-document)). Invoicing a
delivery or receipt names the order and its lines only if the user may read
them; otherwise the invoice names the delivery or receipt alone. A line that
names only a delivery/receipt line still counts against the order
line that document line fulfils: the submit path derives the effective
order line server-side (its own order link when present, else the
delivery/receipt line's link) and never trusts the stored shape. It
sums every non-cancelled invoice line against both source lines
(drafts allocate; cancelled invoices free their quantity) and refuses a
total above either quantity. The conversion routes, a new invoice and the
submit path lock the referenced rows `FOR UPDATE`, always the order lines
before the delivery/receipt lines and each in id order. A new invoice does
this in `before_insert`, before it takes its number, because a gap-free
number is a lock too. So concurrent requests wait for each other and see
each other's drafts, and requests for one invoice each do not deadlock. A
request that writes several invoices still can, for example a bulk create
with a gap-free series: it then answers the retryable 409. A conversion
checks the source, its state and the caller's rights before it locks
anything, and again afterwards. The open-line queries use the same derived expression, so an
order conversion sees quantities billed through a delivery-only
invoice. The conversion routes check the same rule and answer 409 or 400,
but the submit hook is authoritative. Refusals name the drafts that take
up the quantity, if the caller may read them. Source links are plain
data, not links: the optional modules may be absent from the build.

An invoice with a total of zero submits only when every line has the terms
of the source line it bills: currency, rate and discount. These are the
terms of the delivery or receipt line if that has a price, otherwise those
of the order line (a receipt has its order's currency). The same terms decide
whether a line takes its share of the source's amounts. The invoice has no ledger entries (the
posting date must still be open, see `check_posting_date` in [Posting to
the general ledger](./accounting.md#a-document-with-nothing-to-post)), and
its status goes straight to `Paid`.

## Outstanding amounts and payments

The optional `payments` module settles invoices through the
`invoicing.invoices` service. Its contract is intentionally small:
`lock_invoices` loads rows under `FOR UPDATE` in id order,
`party_ledger` returns the original party account and base amount,
`base_currency`/`currency_info`/`quote_rate` expose the currency rules,
and `apply_allocations` maintains `outstanding_amount` and moves
`Unpaid` -> `Partially Paid` -> `Paid` (restoring on cancellation). The
field is server-managed and `allow_on_submit`, and an invoice with
allocations cannot be cancelled. The invariant is `grand_total =
outstanding_amount + sum(submitted allocations)`, enforced by the
service under invoice row locks and checked by the invoice table. A
cancelled invoice stores zero outstanding; amending it starts a fresh
draft and re-submitting restores the full amount. See [Payments: what
they post](./payments.md) for the voucher, FX and matching contracts.

## Cancelling

Cancelling appends reversals through
`erp_core.ledger.reverse_entries` (idempotent) — never an update — and
moves the status to `Cancelled`. The reversal is subject to the same
closed-period rules as any posting: cancelling an invoice of a closed
period refuses with a message to reopen it. Amending a cancelled
invoice copies its rows into a fresh draft (status `Draft`, totals
recomputed) that posts its own voucher.

## Testing a consumer

`modules/invoicing/tests` proves the contract end to end: submit posts
a balanced voucher for both documents, cancel nets the accounts to
zero, receipts/deliveries bill partially and never twice, JPY and KWD
amounts keep their places, and tenant isolation, permissions,
concurrent submits and the submitted-document freeze hold through the
real API. Platform tests never reference this module; a module that
wants to post invoices should consume the same `accounting.posting`
service instead of reusing the invoicing tables.
