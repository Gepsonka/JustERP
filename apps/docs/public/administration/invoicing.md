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

## Upgrade notes: invoices without the order's discount

Until issue #440 was fixed (December 2026), invoices made from a sales
order or a delivery note left out the line discount: they billed the full
price, and tax on it. An order of 3 × 40 less 10% plus 27% tax is 137.16;
its invoice said 152.40. Delivery notes lost the discount and the tax rate
of their order. Purchase orders have no line discount, so purchase invoices
were not affected.

The upgrade changes no existing document. Look for affected ones once, right
after upgrading, with the queries below. They only read, and cover every
company in the database; run them with `psql` or another SQL client, as the
owner of the database.

### Find invoices that billed more than their order

```sql
WITH billed AS (
    SELECT
        i.tenant_id, i.id AS invoice_id, o.name AS sales_order, l.amount AS net,
        round(l.qty * ol.rate * (1 - ol.discount_percent / 100), scale(l.amount)) AS order_net,
        ol.tax_rate, power(10::numeric, -scale(l.amount)) AS smallest_unit
    FROM invoicing.sales_invoice_line AS l
    JOIN invoicing.sales_invoice AS i ON i.id = l.parent_id AND i.tenant_id = l.tenant_id
    LEFT JOIN sales.delivery_note_line AS dl
        ON dl.id::text = l.delivery_note_line AND dl.tenant_id = l.tenant_id
    JOIN sales.sales_order_line AS ol
        ON ol.id::text = coalesce(l.sales_order_line, dl.sales_order_line::text)
        AND ol.tenant_id = l.tenant_id
    JOIN sales.sales_order AS o ON o.id = ol.parent_id AND o.tenant_id = ol.tenant_id
    WHERE i.docstatus <> 2 AND i.deleted_at IS NULL AND l.deleted_at IS NULL
        AND i.currency_code = o.currency_code
)
SELECT
    i.tenant_id, t.name AS company, i.name AS invoice, b.sales_order, i.customer,
    i.posting_date, i.status, i.currency_code,
    sum(b.net) AS billed_net,
    sum(b.order_net) AS order_net,
    sum(b.net - b.order_net) AS overbilled_net,
    round(sum((b.net - b.order_net) * (1 + b.tax_rate / 100)), max(scale(b.net)))
        AS overbilled_with_tax
FROM billed AS b
JOIN invoicing.sales_invoice AS i ON i.id = b.invoice_id AND i.tenant_id = b.tenant_id
JOIN core.tenant AS t ON t.id = i.tenant_id
GROUP BY i.tenant_id, t.name, i.id, b.sales_order
HAVING sum(b.net - b.order_net) > 2 * sum(b.smallest_unit)
ORDER BY t.name, i.posting_date, i.name;
```

Differences of up to two cents a line are rounding and are left out. The list
also has invoices somebody raised on purpose, so compare each with its order.

- A **Draft** still has the wrong price, and submitting it bills that price.
  Enter the discount on its lines, or delete it and create it again from the
  order.
- An **Unpaid** invoice: cancel it, then create it again from the order.
- A **Paid** or **Partially Paid** invoice cannot be cancelled while payments
  are allocated to it. Cancel the payments first, or agree a refund with the
  customer. If the invoice was reported to a tax authority, ask your accountant
  which correction it needs.

### Find delivery notes without the order's discount or tax

An invoice made from a delivery note bills what the note says. These notes
differ from their order and are not cancelled:

```sql
SELECT
    n.tenant_id, t.name AS company, n.name AS delivery_note, o.name AS sales_order,
    n.posting_date, n.docstatus,
    count(*) AS lines
FROM sales.delivery_note_line AS l
JOIN sales.delivery_note AS n ON n.id = l.parent_id AND n.tenant_id = l.tenant_id
JOIN sales.sales_order_line AS ol ON ol.id = l.sales_order_line AND ol.tenant_id = l.tenant_id
JOIN sales.sales_order AS o ON o.id = ol.parent_id AND o.tenant_id = ol.tenant_id
JOIN core.tenant AS t ON t.id = n.tenant_id
WHERE n.docstatus <> 2 AND n.deleted_at IS NULL AND l.deleted_at IS NULL
    AND (l.discount_percent <> ol.discount_percent OR l.tax_rate <> ol.tax_rate)
GROUP BY n.tenant_id, t.name, n.id, o.name
ORDER BY t.name, n.posting_date, n.name;
```

For goods that are not invoiced yet, create the invoice from the **sales
order** instead of the delivery note: it bills the order's discount and tax,
and closes the note's quantities as well.
