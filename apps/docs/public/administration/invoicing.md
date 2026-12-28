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

| Setting                       | Used by           | Fallback when empty                            |
| ----------------------------- | ----------------- | ---------------------------------------------- |
| Base currency                 | Both              | Company currency, country pack, then `USD`     |
| Receivable account            | Sales invoices    | First enabled leaf with type `receivable`      |
| Income account                | Sales lines       | First enabled leaf with root type `Income`     |
| Tax payable account           | Sales tax         | First enabled leaf, type `tax`, root Liability |
| Payable account               | Purchase invoices | First enabled leaf with type `payable`         |
| Expense account               | Purchase lines    | First enabled leaf with root type `Expense`    |
| Tax receivable account        | Purchase tax      | First enabled leaf, type `tax`, root Asset     |
| Years to keep issued invoices | Compliance        | 10 years                                       |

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

## Keeping issued invoices

The law makes a company keep the invoices it issued and received. If the
[Compliance](./compliance.md#invoices-that-the-law-makes-you-keep) module
anonymizes a customer or supplier, their issued invoices therefore keep the
name, address and tax number until the time is over. Then these go by themselves.

**Years to keep issued invoices** in Invoice Settings says how long. The years
count from the end of the year of the posting date: with 8 years, an invoice of
March 2026 is kept through 31 December 2034.
An invoice is kept at least until the end of its last day. The day has to be over
everywhere on earth, so this can take up to a day longer than it does for you.

The default is **10 years**. That is on the safe side for most countries, but it is
not a rule for you: Hungary, for example, asks for 8 years. Too few
years break the accounting law, and too many break the data protection law, so
ask your accountant. Add a year if your period starts later than the
end of the calendar year, for example with a business year that ends in June. A
change applies to all invoices, also to those kept by earlier runs. **With fewer years,
the next night erases the personal data on the invoices whose time is then over.**
Raising the years again does not bring it back.

## Choosing the base currency

The base currency is the currency your books are kept in: every amount in the
general ledger is stated in it. It is set once per tenant, in **Base currency**
on Invoice Settings, as an ISO-4217 code (three letters, stored uppercase) that
with Master data enabled must be an active currency. The ledger keeps two
decimals in it; a document's own currency drives the document's amounts.

**While the field is blank**, the page says which currency is in force and why.
The first of these that is set decides:

1. the **Currency** of the company (with several companies: of the oldest one);
2. the currency of the enabled country pack for that company's country;
3. `USD`. This is only a default: nobody chose it.

With Master data enabled, a company currency that is not active there is
skipped.

**Choose it before the first posting.** Until then you can change it as often as
you like, with two things to know about drafts in a foreign currency:

- **Invoices and payments** take a new rate from Currency Rates when you submit
  them. Without one the submit is refused: save the draft, which clears the old
  rate, and enter the rate against the new base.
- **Journal entries** keep the amounts you converted yourself. The change is
  therefore refused while there are such drafts, and the message says how many.
  Delete them, change the currency and enter them again. A change that comes
  from the company or a country pack while the field is blank is not checked
  this way: look at these drafts yourself.

**A posting fixes it.** The currency in force is written into Invoice Settings,
and changing the company or a country pack no longer moves it:

| Posting                                        | Fixes                                                                                     |
| ---------------------------------------------- | ----------------------------------------------------------------------------------------- |
| An invoice or a payment                        | The currency in force, also the `USD` default: the document shows it as its base currency |
| A journal entry or any other ledger entry      | The currency in force if somebody chose it, not the `USD` default                         |
| Enabling Invoicing when the ledger has entries | The same as a journal entry                                                               |

From then on no change is accepted, from the form, the API, a configuration
apply or module code. That includes books in which every posting was cancelled:
the cancelled entries stay in the ledger. If you only tried the system out in
the wrong currency, start again with a new tenant. A configuration file that
leaves the base currency blank still applies and does not change it; one
exported before the first posting reports a conflict first, like any other
setting changed since, and needs `--force`. Stock
movements do not fix it: they carry quantities, not money.

**If the ledger has entries and nobody chose a currency**, for example because
Accounting was used first, you can still choose one. The page says so. The
existing amounts then count as being in the chosen currency, without
conversion, and the choice is final. You can also fill in the currency of the
company instead. It then applies, the next posting fixes it, and the settings
accept no other one: to use another currency, change the currency of the company
first.

**A company that only bills in another currency** should set the base currency
here before its first posting. Otherwise the **Currency** of the company also
decides the currency of the books.

### When a company really changes its currency

The old books stay as they are, and the new currency starts new books in a new
tenant. Open invoices are entered there again against an account for opening
balances, so that they can be paid without counting the sale, the cost or the
tax twice.

1. **Finish the old books:** post what belongs to the period, close it and close
   the fiscal year. Keep this tenant for reporting and audits, and record no
   more payments in it.
2. **Set up a new tenant** and choose the new base currency before anything is
   posted. Add an account **Opening balances** (root type Equity).
3. **Enter the closing balances** as one journal entry, converted at the rate
   your accountant or the law prescribes. Leave out what customers and
   suppliers owe on the open invoices, and put the difference on **Opening
   balances**. Also leave out prepayments that no invoice has used yet, from
   customers and to suppliers, together with their bank money: they follow in
   step 5.
4. **Enter each open invoice again**, dated on the day of the changeover:
   - the same customer or supplier and due date, and the old invoice number in
     **Source reference**. If the invoice is already overdue, use the day of the
     changeover as the due date and keep the original one in **Remarks**;
   - one line with the amount still open, tax included, and **Opening balances**
     as its income or expense account;
   - no tax: it belongs to the old books. With a country pack, choose a tax
     category that adds none;
   - in the new currency at the converted amount, or, if it stays payable in
     another currency, in that one with the rate that gives the converted amount.
5. **Enter each unused prepayment** as a payment dated on the day of the
   changeover, without an allocation: **Receive** from a customer, **Pay** to a
   supplier. It goes to the advance account in Payment Settings. When the invoice
   comes, cancel and amend the payment and allocate it to the invoice; the period
   of the changeover must be open for that.
6. **Check the balances** now: Opening balances is zero, and the bank matches the
   closing balance. Post a rounding difference to Exchange Gain/Loss.
7. **Record payments** on these invoices as usual, with **Register payment**.

Do not send the re-entered invoices to anybody: the original with its number
stays the valid one. A journal entry cannot replace step 4, because its lines
name a party but no invoice, so nothing could be paid against them.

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
its invoice said 152.40. Purchase orders have no line discount, so purchase
invoices were not affected.

### Find invoices that billed more than their order

A database from before December 2026 cannot be upgraded; it has to be created
again. If you export its data first, look for affected invoices **in the old
database, before you reset it**. The query below only reads, and covers every
company in the database. Run it with `psql` or another SQL client, as the owner
of the database, and keep the list with your export.

```sql
WITH billed AS (
    SELECT
        i.tenant_id, i.id AS invoice_id, o.name AS sales_order, l.amount AS net,
        round(l.qty * ol.rate * (1 - ol.discount_percent / 100), scale(l.amount)) AS order_net,
        ol.tax_rate, power(10::numeric, -scale(l.amount)) AS smallest_unit
    FROM invoicing.sales_invoice_line AS l
    JOIN invoicing.sales_invoice AS i ON i.id = l.parent_id AND i.tenant_id = l.tenant_id
    LEFT JOIN sales.delivery_note_line AS dl
        ON dl.id::text = l.delivery_note_line::text AND dl.tenant_id = l.tenant_id
    JOIN sales.sales_order_line AS ol
        ON ol.id::text = coalesce(l.sales_order_line::text, dl.sales_order_line::text)
        AND ol.tenant_id = l.tenant_id
    JOIN sales.sales_order AS o ON o.id = ol.parent_id AND o.tenant_id = ol.tenant_id
    WHERE i.docstatus <> 2 AND i.deleted_at IS NULL AND l.deleted_at IS NULL
        AND i.currency_code = o.currency_code
)
SELECT
    i.tenant_id, t.name AS company, i.name AS invoice, b.sales_order, i.customer,
    i.posting_date, i.status, i.currency_code,
    count(*) AS overbilled_lines,
    sum(b.net) AS billed_net,
    sum(b.order_net) AS order_net,
    sum(b.net - b.order_net) AS overbilled_net,
    round(sum((b.net - b.order_net) * (1 + b.tax_rate / 100)), max(scale(b.net)))
        AS overbilled_with_tax
FROM billed AS b
JOIN invoicing.sales_invoice AS i ON i.id = b.invoice_id AND i.tenant_id = b.tenant_id
JOIN core.tenant AS t ON t.id = i.tenant_id
WHERE b.net - b.order_net > 2 * b.smallest_unit
GROUP BY i.tenant_id, t.name, i.id, b.sales_order
ORDER BY t.name, i.posting_date, i.name;
```

The amounts are those of the over-billed lines only. Differences of up to two
cents a line are rounding and are left out. The list also has invoices
somebody raised on purpose, so compare each with its order. An invoice whose
currency was changed after it was created from the order is not listed,
because its amounts cannot be compared: check those by hand.

Correct the invoices in the new installation, not in the old one, which would
leave out the discount again:

- A **Draft** was not billed yet. Don't take it over: create it again from the
  order or delivery note.
- For an **Unpaid** invoice, enter the order's discount on its lines when you
  enter it in the new installation, and send the customer the corrected one.
- For a **Paid** or **Partially Paid** invoice, agree a refund with the
  customer. If the invoice was reported to a tax authority, ask your accountant
  which correction it needs.

:::warning Creating an invoice again from the order

**Create Sales Invoice** on a sales order bills everything that is not invoiced
yet, also what has not been delivered. If the old invoice billed a part of the
order, lower the quantities on the new draft to what the old one billed before
you submit it. To bill only what was delivered, create the invoice from the
delivery note.

:::
