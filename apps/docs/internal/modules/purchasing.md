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
  with no metadata defaults (migration `0002` relaxed them to
  nullable): the write path would otherwise store explicit NULLs or
  trip Pydantic serializer warnings on integer defaults, and the order
  hooks fill every one of them in the same transaction. There is no
  stored `received_qty`: the kernel's child lifecycle rule freezes order
  lines once the order submits (migration `0003` dropped the column),
  so received quantities are the live aggregate over submitted receipts
  (see `remaining_for_order`).
- `metadata/workflows/purchase_order_approval.yaml` — the `ARCHITECTURE.md`
  §16 example as module data (Draft, Pending Approval, Approved at
  docstatus 1, Rejected, Cancelled at docstatus 2). The threshold reads
  `approval_cents` (grand total in minor units, maintained by the order
  hooks), not the example's `doc.grand_total`: transitions evaluate
  conditions against the serialized document, where decimals arrive as
  strings that the safe expression language never coerces — a decimal
  comparison is always false at runtime, while integers survive (see the
  workflow file comment and the open question below).
- `metadata/permissions.yaml` — Tenant Admin holds everything;
  Purchase Manager holds the full purchasing set; Purchase User reads
  and creates everything, writes only owned rows (`if_owner`) and
  submits receipts but never orders (withholding `submit` keeps the
  approval workflow the only path to Approved for them); Director reads
  everything and writes orders (approvals judge the `write` grant
  owner-blind). Permissions stay module-owned: no rows for inventory
  entities (the sync refuses them) — purchasers read items and
  warehouses and post stock through the stock roles they hold next to
  the purchase ones.
- `metadata/views/` — list plus form for every entity; kanban for
  Purchase Order grouped by `workflow_state`. Element ids are stable:
  new fields only append new ids, never rename.
- `migrations/` — `0001_init.sql` (the five entity tables through
  `core.create_entity_table`, the supplier-name unique index, the
  status/positive-qty/tax-range checks), `0002_nullable_money.sql`
  (server-filled numerics go nullable), `0003_drop_received_qty.sql`
  (received tracking moves to the submitted-receipt aggregate). New
  tables are never touched by platform migrations.
- `demo/` — suppliers plus one draft order shell. The loader inserts
  parent rows only with no link resolution, so the order carries no
  supplier or lines (its `supplier` column is nullable at the database
  level, required in metadata): open it, pick a supplier, add lines,
  then submit for approval.
- `src/erp_purchasing/` — `totals.py` (pure Decimal money: per-line
  net, header slices, approval cents, plus the currency rounder that
  degrades to 2-decimal half-up without masterdata), `hooks.py` (thin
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
header `subtotal`/`tax_total`/`grand_total`/`approval_cents` (rounded
per-line slices), overwriting whatever the client sent. A `before_update`
hook refuses direct `status` edits: the field is `allow_on_submit` (the
only way the kernel's lifecycle rule permits the receipt hooks' writes on
submitted orders) but engine-managed, and only the hooks move it.

## Approval and receiving

`before_submit` on the order refuses empty orders and dead masters
(drafts outlive them); `on_submit` moves Draft orders to To Receive
(direct submit and the Approve transitions alike); `on_cancel` moves to
Cancelled. `POST /orders/{id}/make-receipt` (`erp_purchasing.api`)
gates on the order `read` grant, judges `write` against the loaded
document (`can(..., doc)`, like the CRM conversion), refuses
non-approved orders (400) and fully received ones (409), pre-checks the
remainder (advisory), and creates the draft receipt through the single
write path. The receipt `before_submit`/`on_submit` hooks re-check the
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

`0001` is the whole schema; `0002` relaxes server-filled numerics to
nullable; `0003` drops the unmaintainable `received_qty`. Later changes
are additive-first: new columns arrive nullable or defaulted, select
choices change through new check-constraint migrations — never edit
`0001`, `0002` or `0003`.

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
