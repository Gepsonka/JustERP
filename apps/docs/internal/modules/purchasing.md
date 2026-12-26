---
title: Purchasing module
---

Implementation notes for the optional first-party purchasing module
(`modules/purchasing/`, `ARCHITECTURE.md` §9.11, issues #49, #79). The
public [user and admin guide](/modules/purchasing) describes what the
module does; this page describes how it is built and the contracts later
changes must keep.

## Layout

- `module.yaml` — manifest: version, `provides.features:
[purchasing.orders, purchasing.invoice_sources]`, `uses`
  ([`masterdata.currency`, `printing.formats`], both `skip`), `api_prefix: /api/v1/purchasing`,
  navigation for the three record types under **Purchasing**. One hard
  `depends` (`inventory >=0.1`, never `core`: the kernel is not a
  module); no frontend package (the generic list/form/kanban views need
  no custom UI).
- `metadata/entities/` — `Supplier`, `PurchaseOrder` (submittable)
  plus the `is_child` `PurchaseOrderLine` (written only through the
  parent's `lines` field), `PurchaseReceipt` (submittable) plus the
  `is_child` `PurchaseReceiptLine`. Money columns are plain numerics
  with no defaults: the write path would otherwise store explicit NULLs or
  trip Pydantic serializer warnings on integer defaults, and the order
  hooks fill every one of them in the same transaction. There is no
  stored `received_qty`: the kernel's child lifecycle rule freezes order
  lines once the order submits,
  so received quantities are the live aggregate over submitted receipts
  (see `remaining_for_order`).
- `metadata/workflows/purchase_order_approval.yaml` — the `ARCHITECTURE.md`
  §16 example as module data (Draft, Pending Approval, Approved at
  docstatus 1, Rejected, Cancelled at docstatus 2), plus **Revise** from
  Rejected to Draft for the buyer. Its conditions compare
  `approval_cents` with `approval_limit_cents`, not the example's
  `doc.grand_total`: transitions evaluate conditions against the
  serialized document, where decimals arrive as strings that the safe
  expression language never coerces, while integers survive (see "The
  approval limit" and the open question below).
- `metadata/permissions.yaml` — Tenant Admin holds everything;
  Purchase Manager holds the full purchasing set; Purchase User reads
  and creates everything, writes only owned rows (`if_owner`) and
  submits receipts but never orders (the approval workflow is the only
  path to Approved for every role, #410); Director reads
  everything and writes orders (approvals judge the `write` grant
  owner-blind). Permissions stay module-owned: no rows for inventory
  entities (the sync refuses them) — purchasers read items and
  warehouses and post stock through the stock roles they hold next to
  the purchase ones.
- `metadata/views/` — list plus form for every entity; kanban for
  Purchase Order grouped by `workflow_state`. Element ids are stable:
  new fields only append new ids, never rename.
- `migrations/` — generated from the entity metadata by `erp db revision`:
  `0001_init.sql`, and `0002_approval_limit.sql` (the settings table, and the
  order's exchange rate and approval limit).
- `demo/` — suppliers, then one draft order for one of them. The loader inserts
  no child rows, so its lines are added in the app.
- `src/erp_purchasing/` — `totals.py` (pure Decimal money: per-line
  net, header slices, plus the currency rounder that
  degrades to 2-decimal half-up without masterdata), `approval.py` (what
  the workflow compares: value, rate and limit), `hooks.py` (thin
  `(doc, ctx)` adapters over the totals and the receipt flow),
  `api.py` (`POST /orders/{id}/make-receipt`), `fixtures.py` (the two
  default print formats). `on_install`/`on_upgrade` seed only the print
  formats (idempotent, tenant edits survive); no business data, ever.

## Totals

The write path validates the parent before its child rows exist, so no
validate-time code ever sees the final line set — totals apply in
`after_insert`/`after_update` instead, the earliest points with
database-visible lines (the response re-reads the row, so every read
sees computed money). Each write recomputes every line `amount`
(rounded pre-tax net, so amounts sum to the subtotal exactly) and the
header `subtotal`/`tax_total`/`grand_total` (rounded tax on each rounded
net, in the order currency's own places, as on the invoice) and the approval
fields, overwriting whatever the client sent. A `before_update`
hook refuses direct `status` edits: the field is `allow_on_submit` (the
only way the kernel's lifecycle rule permits the receipt hooks' writes on
submitted orders) but engine-managed, and only the hooks move it.

## The approval limit

`approval.py` (#426). Keep these rules, each closes a way around the
Director:

- The value is the grand total of the **positive** lines, computed and rounded
  by the function that computes the order's own. Receipts are per line, so a
  negative line must not lower it.
- It is compared in hundredths of the base currency, a fraction counting as a
  whole one, and the limit has at most two decimals. So the comparison is
  exact, also for three-decimal currencies and converted amounts.
- It is in the base currency: `invoicing.invoices` when that feature is on,
  else the country pack's currency, else USD.
- The rate is compared with **today's** quote, never the one of the order
  date, because the buyer chooses that date. The value goes by the higher of
  rate and quote. An amendment takes the latest quote; without one its rate and
  value stay empty, since the copied rate may be against an older base currency. `rate_tolerance_percent` of the settings is how far they may differ.
  Without a quote `approval_limit_cents` is `-1` (`DIRECTOR_ONLY`).
- The limit is `purchasing.PurchasingSettings.approval_limit`. Only the Tenant
  Admin may write it. `reroute_open_orders` copies a new limit to all drafts,
  so they get a new version and an approval in flight answers 409.
- The condition goes by what the last save stored. `_check_approval_basis`
  values the order again, with today's quote and base currency, and refuses if
  the answer is stricter now: in `before_transition` when the order is sent for
  approval or approved, and in `before_submit` under the row lock.
- An order without `approval_limit_cents` (saved before the limit existed) gets
  its own message, and `MissingLimitNote` shows it on the form.
- An order counts as approved in the states `approved_states` returns, not by
  `docstatus`: `Approved`, and a company's own submitted stages that are only
  reached through it.
  `make-receipt`, the receipt submit and `purchasing.invoice_sources` check it.
  The receipt submit locks the order before it looks.
- A receipt line has the order line's price or none: Invoicing bills the
  receipt's price.

`RelatedOrdersNote` on the form lists the supplier's other orders of the last
30 days through the generic list endpoint, so it counts only what the reader
may see. It goes by `created_at`, which the buyer cannot set. The route has no
grant of its own: whoever can read the order, also through a share, can ask.

## Approval and receiving

`before_submit` on the order refuses empty orders and dead masters
(drafts outlive them); `on_submit` moves Draft orders to To Receive
(direct submit and the Approve transitions alike); `on_cancel` moves to
Cancelled. `POST /orders/{id}/make-receipt` (`erp_purchasing.api`)
gates on the order `read` grant, judges `write` against the loaded
document (`can(..., doc)`, like the CRM conversion), refuses
non-approved orders (400) and orders with nothing left (409), and creates
the draft receipt through the single write path. It checks the order,
takes its row lock and checks it again, and what draft receipts hold is not offered
again; refusals name those drafts (`erp_core.competing_drafts`). Submitting
counts submitted receipts only: goods physically arrive, so a forgotten
draft must not stop them. The receipt `before_submit`/`on_submit` hooks re-check the
remainder authoritatively under the order's row lock (concurrent submits
serialize instead of over-receiving), refresh the status from the
aggregate with the in-flight delta (the aggregate cannot see the receipt
mid-submit/cancel), then create and submit the Receipt
`inventory.StockEntry` through the engine services and link it back on
the receipt with a version-safe direct SQL update (a `patch_document`
inside the submit would trip the optimistic lock). `on_cancel` gives
the quantities back to the aggregate, refreshes the status (a cancelled
order keeps Cancelled), and cancels the linked entry: a reversal that
would drive a Bin negative is refused by the ledger and the whole
cancel rolls back.

## Testing

- `modules/purchasing/tests/` — the full flow through the real API
  (totals incl. rounding and client overwrite, the 100000 threshold
  choosing Manager vs Director, reject-needs-comment, stale-version
  409, role 403s, direct `workflow_state`/`status` writes refused,
  partial receipts, over-receipt refusal at draft and submit, 409 when
  fully received, Bin up on submit and down on cancel, consumed-stock
  cancel failure, owner-aware action grant, stock-grant 403, the
  permission matrix, tenant isolation, strict absence of the module
  routes, `on_install` seeding formats but no business data, and the
  migration-plus-sync upgrade contract), plus pure suites for the money
  formula and the metadata/manifest/workflow shapes. Submitted documents
  and ledger rows stay behind by design (lifecycle-frozen, append-only)
  — teardown deletes drafts and the tenant.
- `db/tests/034_purchasing_test.sql` — pgTAP:
  client roles without grants, supplier-name uniqueness, the
  status/positive-qty/tax-range checks.

## Upgrade notes

Change the entity metadata and generate the next migration; never edit an
applied one. An order saved before `0002` has no approval limit, so it cannot
be approved: reject it, and the buyer revises and saves it, or save the
Purchasing Settings, which sets the limit on every open order.

## Open questions for the platform

- Workflow conditions cannot compare decimals: transitions evaluate
  against the serialized document (decimals as strings, never
  coerced), so the `ARCHITECTURE.md` §16 `doc.grand_total`
  comparisons are always false at runtime. The module routes on the
  integer `approval_cents` copy instead. A platform fix (numeric-aware
  condition values) would let the workflow return to the documented
  shape.
- Generic PATCH writes back serialized date strings for omitted date
  fields and the database refuses them: editing an order without
  resending its dates fails. Full-form writes (the web client sends
  every field) are unaffected.
