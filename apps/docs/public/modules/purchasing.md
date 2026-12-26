---
title: Purchasing
sidebar_position: 4
---

The Purchasing module (`purchasing`, version 0.1.0) buys stock from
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
order date, an optional required-by date, the currency, and the order
lines. Each line names an inventory item, a quantity (always positive),
a rate, and a tax rate percent. Line amounts and the order totals
(subtotal, tax, grand total) are computed for you on every save — what
the form shows is what the server stored, never what anyone typed. They
are rounded with the order currency's own decimal places when Master data
is enabled, and the invoice for the order has the same totals.

Orders start as drafts and move through the approval workflow below.
Approving an order sets its status to **To Receive**; each submitted
receipt moves the received quantities forward until the order is
**Completed**. Cancelling an approved order sets it to **Cancelled**.
Move orders across the **Kanban board** grouped by workflow state to
see the pipeline at a glance.

### Purchase Receipt

What a supplier delivered against an approved order (`PUR-RCT-00001`,
…): the supplier, the purchase order, the posting date, the warehouse
the goods land in, and the receipt lines. Each line receives part of
one order line. Receipts start as drafts: edit and delete freely.
**Submit** checks every line against what is still open on the order,
moves the order forward (to **To Receive**, then **Completed**), and
posts the quantities to stock in that warehouse. **Cancel** takes the
quantities back off the order and reverses the stock posting. Cancelling
a receipt whose stock already left is refused, so the books can never
show negative stock.

## Approving an order

Open a draft order and press **Submit for Approval** (Purchase Users).
The order waits in **Pending Approval** until:

- a **Purchase Manager** presses **Approve** — for orders up to 100000;
- a **Director** presses **Approve (Director)** — for orders above
  100000;
- either of them presses **Reject** with a comment explaining why.

The threshold is the order's grand total. Approving submits the order
and opens it for receiving. Rejecting ends its approval: the order can still
be edited, but not sent for approval again. Tenants may
tighten the flow (lower thresholds, extra steps) through workflow
customizations — see [Workflows](../administration/workflows.md).

These steps are the only way to approve or cancel an order; there is no
plain Submit. A Purchase Manager cancels an approved order with **Cancel**.
Amending a cancelled order creates a draft that needs approval again. For a
rejected order, create a new one.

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

Submit the receipt to post stock. Two receipts racing for the last
units serialize: the second submit is refused with what is still open,
so stock is never received twice. Drafts do not count here: goods that have
arrived can always be received, even if somebody left a draft behind.

## What you can do

- **List** every record type: search by name, filter by status and
  dates, sort any standard column, page through 20 at a time. The
  default sort is most recently modified.
- **Board** purchase orders by workflow state on their Kanban view:
  drag cards between columns, or use each card's **Move to** menu with
  the keyboard.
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
  delete everything, approve orders up to 100000, submit and cancel.
- **Purchase User** — read and create everything, edit only records
  they own, submit orders for approval, submit (but not cancel)
  receipts. Ordering items and warehouses reads the inventory masters,
  and submitting a receipt posts stock, so purchasers who receive
  goods also hold a stock role (Stock User or Stock Manager).
- **Director** — read everything, approve orders of any size above the
  threshold through **Approve (Director)**.

Export and print grants exist but the toolbar's **Import** and **Export**
buttons are disabled in this build (“Import is not available in this
build”) — see [What is not available yet](../not-available-yet.md).
Standard print formats ship with the module: **Standard Purchase
Order** and **Standard Purchase Receipt**.
