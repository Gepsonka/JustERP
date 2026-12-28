---
title: Sales module
---

Implementation notes for the optional first-party sales module
(`modules/sales/`, `ARCHITECTURE.md` §9.11, issue #48). The public
[user and admin guide](/modules/sales) describes what the module
does; this page describes how it is built and the contracts later
changes must keep.

## Layout

- `module.yaml` — manifest: version, `depends: [crm, inventory]`
  (customers and items are required masters, nothing else is hard),
  `provides.features: [sales.pricing, sales.invoice_sources]`, `uses:
masterdata.currency` and `printing.formats` (both `skip`), the stable `api_prefix`
  (`/api/v1/sales`), navigation under **Sales**. No frontend package:
  the generic list/form/kanban views need none, so the web module
  index is untouched.
- Entities — `Quotation` (+ `QuotationLine`),
  `SalesOrder` (+ `SalesOrderLine`, submittable), `DeliveryNote` (+
  `DeliveryNoteLine`, submittable), `ItemPrice`. All tenant-scoped with
  the engine's standard fields; ownership is the standard `owner_id`
  column. Totals (`subtotal`, `discount_total`, `tax_total`,
  `grand_total`) and line `amount` are intentionally **writable**
  metadata: `read_only` fields stay readable (lists, gets, filters,
  sorts), and these money fields must stay visible in reads, so the
  module keeps them writable and recomputes them after every create
  and update instead, overwriting anything the client supplied.
- Views, below their entity in `definitions/` — list plus form for every entity; kanban for
  Sales Order by `status`. Element ids are stable: new fields only
  append new ids.
- `metadata/permissions.yaml` — Tenant Admin holds everything; Sales
  Manager holds the full sales set; Sales User reads and creates
  everything but writes only owned rows (`if_owner`, one row per
  entity) and submits (never cancels) the submittable ones; Stock User
  reads everything and creates, submits and edits-own Delivery Notes.
  The loader rejects cross-module rows, so the sales roles reach the
  CRM and inventory masters through role composition (Sales User +
  Stock User), never through widened grants.
- `migrations/` — `0001_init.sql`, generated from the entity metadata by
  `erp db revision`. The order's customer, the note's warehouse and every other
  link are foreign keys: what a document names cannot be deleted (409).
- `demo/` — `quotations.yaml`: one draft for a demo CRM customer. The loader
  inserts no child rows, so its lines are added in the app.
- `src/erp_sales/` — `pricing.py` (`sales.pricing` default),
  `totals.py` (Decimal math), `controllers.py` (owner controllers),
  `documents.py` (post-write recalculation plus delivery tracking),
  `hooks.py` (lifecycle wiring), `api.py` (flow actions),
  `fixtures.py` (print formats).

## Totals in the controller (§10.4)

The owner controllers own `compute_totals` — the single implementation
of the money math — but `validate` cannot run it: the engine hands
controllers only the parent columns on create and update (child rows
land in the child table after `before_insert`; see
`erp_api.resource.write`). The module's `after_insert` /
`after_update` hooks therefore call the computation once the lines are
stored and persist line amounts plus header totals with the same
connection. Raising rolls the write back, so a refused document leaves
no trace.

Lines are priced by `erp_core.line_amounts`, which invoicing uses as well,
so an order, its delivery notes and its invoices show the same figures. A
delivery note line that is on its order line's terms takes its share of the
order line (`_OrderShares`): what is delivered so far less what earlier
notes took. It stores `discount_amount` and `tax_amount` next to `amount`,
because a share cannot be calculated again from the line alone; invoices
made from the note use them.

Server-managed fields keep their integrity through guards instead: `status` (Sales Order) and
`stock_entry` (Delivery Note) reset on insert (so amendments start clean)
and refuse client edits on update, while the hooks move them through raw SQL.

## Pricing service (§10.7)

`price_for(connection, tenant_id, item, customer, quantity, on_date, *,
currency="USD")` returns the rate or `None`. The default reads the
latest `sales.ItemPrice` for the item and currency whose validity range
covers the date (open ends allowed); `customer` and `quantity` exist
for overrides. A missing price refuses the line with a 400 — rates are
mandatory, guessing is not. Compatibility is structural (same accepted
arguments; async stays async), checked at registry freeze; the unit
suite pins provide-then-override through a fresh registry.

## Flow actions

`POST /quotations/{id}/make-order` and
`POST /orders/{id}/make-delivery` (`erp_sales.api`):

- Gate on the `read` grant for the source; judge the `write` grant
  against the loaded source document (`can(..., doc)`): owner-only
  writers convert and deliver only their own documents (403 otherwise),
  exactly like the CRM lead conversion. Every write runs through the
  single write path (`create_document` in the request transaction).
- `make-order` requires `Accepted` (400 otherwise), copies customer,
  currency and resolved-rate lines, and refuses reconversion with a 409
  pointing at the existing order (probed by `source_quotation`).
- `make-delivery` requires a submitted order (400), resolves the
  warehouse through the generic read (404 cross-tenant), defaults to
  every undelivered quantity, and 409s when nothing is left. Partial
  `lines` are validated against the undelivered rest (400 over-delivers).
  It checks the order, locks its lines in id order and checks it again, so
  simultaneous requests see each other's drafts. A new note, also one
  written by hand, locks the order lines it names in `before_insert`, before
  it takes its number. Both refusals name the
  drafts in the way (`erp_core.competing_drafts`).

## Delivery stock posting

Submitting a Delivery Note creates and submits an
`inventory.StockEntry` of type Issue (via `ctx.insert` plus
`submit_document`, so the caller's Stock Entry grants apply; a workflow on
stock entries is skipped on record, see [workflows](../workflows.md)) and stamps
it back in `on_submit`; cancelling the note cancels that entry in
`before_cancel`, whose reversals restore the bins. Guards run in
`before_submit`: the order must be submitted, linked lines must name
that order's lines with matching items and stay within the undelivered
rest (submit counts the note itself, so the current note is excluded).
Manual lines without an order link skip the order guard but still move
stock — and never complete the order. Completion counts submitted notes
only (drafts allocate); cancellation reopens a completed order when the
rest is no longer covered.

Cancelling a sales order is refused while non-cancelled delivery notes
allocate it; cancelling moves its status to `Cancelled` (the kernel's
lifecycle write hook freezes everything else, so `status` is `allow_on_submit`).
The order status flips to `To Deliver` on submit and `Completed` when
submitted deliveries cover every line.
