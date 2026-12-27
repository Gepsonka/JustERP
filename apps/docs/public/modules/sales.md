---
title: Sales
sidebar_position: 4
---

The Sales module (`sales`, version 0.1.0) runs the quote-to-delivery
flow: price a quotation, convert it to a sales order, and ship delivery
notes that post stock. It depends on `crm` (customers) and `inventory`
(items, warehouses, the stock ledger) and is enabled per tenant (see
[Managing modules](../administration/modules.md)). When enabled, a
**Sales** section appears in the sidebar with Quotations, Sales Orders,
Delivery Notes and Item Prices.

Record names are assigned automatically (`SAL-QTN-00001`,
`SAL-ORD-00001`, `SAL-DN-00001`, and so on).

## The records

### Quotation

The opening offer to a customer (`SAL-QTN-…`): the customer, the date
the offer is valid until, the currency (a plain 3-letter code such as
`EUR`, `USD` by default), and the priced lines. Each line names an
item, a quantity (always positive), a rate, a discount percent and a
tax rate percent; the line amount and all header totals are computed by
the server after every save — any values you send are overwritten.

Quotes move `Draft` → `Sent` → `Accepted` (or `Expired` / `Lost`)
through ordinary edits. Accept a quote, then convert it (below): the
conversion refuses drafts with a clear error and refuses a second
conversion with a conflict that points at the existing order.

### Sales Order

The confirmed demand a quotation turns into (`SAL-ORD-…`): the
customer, the accepted source quotation, the order and delivery dates,
and the lines copied from the quote. Orders start as drafts; only the
delivery date may still change after submit.

Submitting moves the order `Draft` → `To Deliver`. Deliveries then move
it to `Completed` once every line is fully shipped; cancelling sets
`Cancelled`. The status is server-managed — sending it in an edit is
refused — and an order with live delivery notes cannot cancel until the
notes are gone.

Move orders across the **Kanban board** grouped by status.

### Delivery Note

The shipment against a submitted order (`SAL-DN-…`): the customer, the
source sales order, the posting date, the warehouse the goods leave
from, and the shipped lines. Each line optionally names the order line
it delivers, which must be a line of the note's order; lines without that
reference still move stock but never count toward the order.

Submitting creates and submits a stock **Issue** entry for the lines
and stamps it back on the note; cancelling the note cancels that entry
and the ledger reversals restore the bins. A submit that would drive
any balance below zero is refused with a clear error and posts nothing.
Partial deliveries are normal: deliver what is on hand, deliver the
rest later, and over-delivery is refused both when creating the note
and when submitting it. Draft notes count as delivered here, also when
several people make a delivery at the same moment. If drafts take up the
quantity, the message names the ones you may see.

### Item Price

The default selling rate of one item in one currency (`SAL-PRI-…`):
the item, the currency, the price (always positive), and an optional
validity range (`Valid from` / `Valid until`, open ends mean since
forever / no end). When a document line leaves its rate empty, the
latest price covering the document date fills in; a line with no price
is refused. Tenants with contracts or price lists replace this lookup
(see [Pricing](#pricing) below).

## The flow

1. Create a **Quotation**, add lines (rates fill from the price list),
   then move it to `Sent` and `Accepted`.
2. Press **Make order** — or call
   `POST /api/v1/sales/quotations/{id}/make-order` (see the
   [API reference](../api-reference/paths.md)) — to create the
   **Sales Order** draft with the quoted lines, and **submit** it.
3. Press **Make delivery** — or call
   `POST /api/v1/sales/orders/{id}/make-delivery` with the warehouse
   (and optionally a partial line selection) — to create the
   **Delivery Note** draft, then **submit** it to post stock.
4. Cancel the note to reverse the shipment; deliver the rest to complete
   the order.

The flow actions are idempotent where it matters: converting twice is a
conflict pointing at the existing order, and delivering a fully
delivered order is a conflict too. Another tenant's documents read as
not found on every action.

## Money math

Every amount stays decimal — never float. Each line rounds with the
document currency's own decimal places and rounding rule when Master
data is enabled (whole yen for `JPY`, for example), otherwise plain
2-decimal half-up rounding. Header totals are exact sums of the rounded
lines: subtotal, discount, tax, grand total.

A delivery note has the rate, discount and tax rate of its order. The
notes for parts of an order add up to the order exactly: the last one
takes what rounding left over.

## Printing

The module ships default print formats for quotations, sales orders and
delivery notes where the Printing module is enabled (island rows the
API refuses to delete — disable or copy them). Open a sales order and
preview **Standard Sales Order** to render it to HTML; PDF rendering
needs file storage configured, like every other format. The formats name the
customer, the items and the order for whoever may read those records: without the
role Stock User the items are left out.

## Pricing

`sales.pricing` is the one place sales documents ask for a unit rate.
The default reads the module's own Item Price rows; a dependent module
replaces the lookup through the service registry's override mechanism:

```python
# erp_contracts/__init__.py
ctx.services.override("sales.pricing", ContractPricing())
```

The replacement must keep the default's signature —
`price_for(connection, tenant_id, item, customer, quantity, on_date, *,
currency="USD")` returning the rate or `None` — and declare the
dependency (`depends: [sales]`, or `optional_depends`); incompatible
replacements fail the install with a named error instead of silently
changing prices. The override is resolved per request through
`ctx.services.optional("sales.pricing")`, so tenants without the
replacement keep the default.
