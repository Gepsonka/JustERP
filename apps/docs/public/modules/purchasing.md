---
title: Purchasing
sidebar_position: 4
---

The Purchasing module (`purchasing`, version 0.3.0) buys stock from
suppliers: supplier master data, purchase orders with an approval
workflow, and purchase receipts that post stock. It needs the
`inventory` module (items and warehouses) and is enabled per tenant
(see [Managing modules](../administration/modules.md)). When enabled, a
**Purchasing** section appears in the sidebar with Suppliers, Purchase
Orders and Purchase Receipts.

Record names are assigned automatically (`SUP-00001`, `PUR-ORD-00001`,
`PUR-RCT-00001`, and so on).

## The records

### Supplier

Who you buy from (`SUP-00001`, …): a name (unique), tax ID, email,
phone, payment terms in days, and a currency (a plain 3-letter code
such as `USD`). Suppliers can be **Disabled** — disabled suppliers take
no new orders.

### Purchase Order

What you asked a supplier for (`PUR-ORD-00001`, …): the supplier, the
order date, an optional required-by date, the currency, the exchange rate if
the currency is not your base currency, and the order lines. Each line names an inventory item, a quantity (always positive),
a rate, and a tax rate percent. Line amounts and the order totals
(subtotal, tax, grand total) are computed for you on every save — what
the form shows is what the server stored, never what anyone typed. They
are rounded with the order currency's own decimal places when Master data
is enabled, and the invoice for the order has the same totals.

Orders start as drafts and move through the approval workflow below.
Approving an order sets its status to **To Receive**; each submitted
receipt moves the received quantities forward until the order is
**Completed**. Cancelling an approved order sets it to **Cancelled**.
The **Kanban board**, grouped by workflow state, shows the pipeline at a
glance.

### Purchase Receipt

What a supplier delivered against an approved order (`PUR-RCT-00001`,
…): the supplier, the purchase order, the posting date, the warehouse
the goods land in, and the receipt lines. Each line receives part of
one line of that order: a line of another order is refused as soon as you
save. Receipts start as drafts: edit and delete freely.
**Submit** checks every line against what is still open on the order and
against its price (leave the rate empty, or enter the order's),
moves the order forward (to **To Receive**, then **Completed**), and
posts the quantities to stock in that warehouse. **Cancel** takes the
quantities back off the order and reverses the stock posting. Cancelling
a receipt whose stock already left is refused, so the books can never
show negative stock.

## Approving an order

Open a draft order and press **Submit for Approval** (Purchase Users).
The order waits in **Pending Approval** until:

- a **Purchase Manager** presses **Approve** — for orders up to the approval
  limit;
- a **Director** presses **Approve (Director)** — for orders above it;
- either of them presses **Reject** with a comment explaining why.

Approving submits the order and opens it for receiving. The buyer takes a
rejected order back to Draft with **Revise**, changes it and sends it again.
Tenants may tighten the flow (extra steps and conditions) through workflow
customizations — see [Workflows](../administration/workflows.md).

### The approval limit

A Tenant Admin sets the limit in **Purchasing → Purchasing Settings**. It is
100000 until you change it, in your base currency and including tax, with at
most two decimals. A new limit applies at once to every order that is not approved yet.

The value compared with the limit is the grand total of the order, to the
smallest unit of its currency. It differs in these cases:

- **Discount lines do not lower it.** Only the lines with a positive amount
  count, because goods can be received without the discount.
- **Other currencies are converted** at the order's exchange rate. Leave the
  rate empty, or empty it again later, to use the latest Currency Rate from
  Master data. A rate you enter
  may differ from the latest one by at most 10%; a Tenant Admin can change this
  in Purchasing Settings. If your rate is the lower one, the value goes by the
  latest rate. A new or changed order without any rate cannot be saved. Only
  an amendment starts without one if Master data has none.
- **A rate nobody can check** needs the Director, whatever the amount. This
  happens when Master data has no rate for the currency.

The value is checked again when the order is sent and when it is approved. If
the exchange rate, the base currency or the limit has changed so that it would
now need more than a Purchase Manager, the step is refused: save the order
again with the current rate and send it again. An order that already waits is
rejected first, then revised. An amendment in another currency takes the latest
rate; if Master data has none, enter the rate before you send it.

The base currency is the one in Invoice Settings, else that of your country
pack, else USD.

Several smaller orders are not blocked. While an order waits for approval, its
form shows how many other orders to the same supplier wait for approval or are
approved, created in the last 30 days, and what they add up to in the base
currency. Drafts, rejected and cancelled orders do not count, and neither do
orders you may not see.

These steps are the only way to approve or cancel an order; there is no
plain Submit. A Purchase Manager cancels an approved order with **Cancel**.
Amending a cancelled order creates a draft that needs approval again.

## Receiving goods

Open an approved order and call **Make receipt** (or POST
`POST /api/v1/purchasing/orders/{id}/make-receipt`, see the
[API reference](../api-reference/paths.md)): it drafts a receipt for
everything still open, or for the lines and quantities you pass for a
partial receipt. What earlier drafts hold is not offered again, so two
people who press the button at the same moment do not draft the same goods
twice. Requesting more than is open is refused, and an order with nothing
left answers with a conflict instead of an empty receipt. The message names
the drafts that are in the way, if you may see them.

Only an order in the state **Approved** can be received or invoiced, also when
you create the receipt or invoice by hand.

Submit the receipt to post stock. Two receipts racing for the last
units serialize: the second submit is refused with what is still open,
so stock is never received twice. Drafts do not count here: goods that have
arrived can always be received, even if somebody left a draft behind.

## What you can do

- **List** every record type: search by name, filter by status and
  dates, sort any standard column, page through 20 at a time. The
  default sort is most recently modified.
- **Board** purchase orders by workflow state: open the **Kanban** tab above
  the list. Cards
  move when you take a step on the order's form, not by dragging.
- **Create** any record with the list's **New** button — only the
  supplier and dates (plus lines on orders and receipts) are required.
- **Edit** drafts and **Save**. Submitted orders and receipts are
  frozen; the fulfillment status still moves as receipts submit and
  cancel.
- **Comment and @mention** colleagues on the Activity panel; the full
  history of each record is there too.
- **Add custom fields** (Tenant Admin) with Customize, exactly as
  described in [Custom fields](../administration/custom-fields.md).

## Who can do what

- **Tenant Admin** — everything on every purchasing record.
- **Purchase Manager** — as Tenant Admin: read, create, edit and
  delete everything, approve orders up to the limit, submit and cancel.
  Cannot change the limit.
- **Purchase User** — read and create everything, edit only records
  they own, submit orders for approval, submit (but not cancel)
  receipts, and print all of them. Ordering items and warehouses reads the inventory masters,
  and submitting a receipt posts stock, so purchasers who receive
  goods also hold a stock role (Stock User or Stock Manager).
- **Director** — read everything, approve orders of any size above the
  limit through **Approve (Director)**, and print orders.

With the import and export module, Purchase Managers and Tenant Admins see the
list toolbar's **Export** button. A Purchase User sees **Import** only, and a
Director neither: exporting has its own right. See
[Importing and exporting](import-export.md).
Standard print formats ship with the module: **Standard Purchase
Order** and **Standard Purchase Receipt**. They name the supplier, the items, the
order and the warehouse for whoever may read those records: without the role
Stock User the items are left out.
