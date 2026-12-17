---
title: Inventory module
---

Implementation notes for the optional first-party inventory module
(`modules/inventory/`, `ARCHITECTURE.md` §9.11, issues #50, #79). The
public [user and admin guide](/modules/inventory) describes what the
module does; this page describes how it is built and the contracts later
changes must keep.

## Layout

- `module.yaml` — manifest: version, `provides.features:
[inventory.stock, inventory.items]`, `uses: [{feature: masterdata.uom, fallback:
skip}]`, `api_prefix: /api/v1/inventory`, navigation for the five
  entities under **Inventory**. One hard `depends` (`core >=0.1`); no
  frontend package (the generic list/form views need no custom UI).
- `metadata/entities/` — `Item`, `Warehouse`, `StockEntry`
  (submittable), `StockEntryLine` (`is_child`, written only through the
  parent's `lines` field), `StockLedgerEntry` (the `ledger` block:
  dimensions `[warehouse, item]`, amounts `[qty]`, `allow_negative:
false`), `Bin` (the read-only cache over
  `stock_ledger_entry_balance`). `Item.uom` is deliberately a plain
  `data` code, never a link: masterdata is an optional feature, and a
  link would need a hard dependency (§9.12, [optional
  modules](/modules/optional-modules)).
- `metadata/views/` — list plus form for the three writable entities;
  list only for the read-only `Bin` and `StockLedgerEntry`.
- `metadata/permissions.yaml` — Tenant Admin holds everything on the
  writable entities; Stock Manager holds the full stock set; Stock User
  reads everything, creates and submits Stock Entries, and edits their
  own drafts (`write` with `if_owner` — the write row is what makes
  field writes pass, see `erp_core.permissions.can`). `Bin` and
  `StockLedgerEntry` carry read-only grants for every role: the generic
  API lists and inspects but never writes them.
- `migrations/0001_init.sql` — the six entity tables through
  `core.create_entity_table`, the ledger wiring through
  `core.apply_ledger_standards`, the balance dimension unique index, and
  the engine-internal `inventory.reorder_state` (no metadata entity, no
  generic API surface).
- `demo/` — items, one warehouse and one draft receipt. The loader
  inserts parent rows only (no lines, no submit), so the receipt is an
  example: submit it with lines to post stock.
- `src/erp_inventory/` — `posting.py` (submit-time validation plus
  ledger writes on an explicit connection, no commit), `service.py`
  (the `inventory.stock` facade), `hooks.py` (thin `(doc, ctx)`
  adapters), `api.py` (`GET /stock`), `jobs.py` (the reorder schedule).
  `on_install` seeds the default `Main` warehouse per tenant
  (presence-by-name, like masterdata fixtures).

## Posting

`before_submit` validates against the stored lines (the submit doc is
minimal): at least one line, positive quantities, live enabled stock
items, per-type warehouses (receipt: target only, issue: source only,
transfer: both and different), and UOM codes when `masterdata.uom` is
available (skipped otherwise — `asyncpg.UndefinedTableError` reads as
absent, never as failure). `on_submit` posts every leg in one
`post_entries` call, so a transfer is atomic and a negative posting
refuses with nothing left behind; `before_cancel` calls
`reverse_entries` (idempotent). All three run in the document's
transaction, so a refusal rolls the submit/cancel back with the ledger
writes. The per-dimension advisory lock inside `post_entries` serializes
concurrent submits on one bin.

`Warehouse.validate` refuses self-parents and ancestor loops; link
existence and tenant scope stay with the generic write path (re-checked
at submit, because drafts outlive their masters).

## Balance route and service

`GET /api/v1/inventory/stock?item=&warehouse=` reads through the generic
`read_document` (foreign masters are 404) and answers from the
`inventory.stock` service over the Bin cache (`?warehouse=` narrows to
one row, otherwise the total plus the per-warehouse breakdown;
quantities serialize as decimal strings). The router declares only the
`Bin` read grant; the mount adds auth, tenant, rate-limit and
enablement, so tenants without the module get the bare 404. Other
modules call the same service through
`ctx.services.optional("inventory.stock")` — Sales and Purchasing will
use `get_balance`/`available` through the `inventory.stock` feature
without importing this package.

## Reorder check

`inventory.reorder_check` (`0 5 * * *`, after the nightly rebuild) joins
bins to live, enabled items with a reorder level and enabled warehouses.
Below-level bins insert `inventory.reorder_state` (`ON CONFLICT DO
NOTHING`) and emit `inventory.stock.below_reorder` through the outbox
(`entity_key: inventory.Bin`, payload: item, warehouse, qty,
reorder_level) only on insert — one event per breach until recovery.
Recovered (or removed/disabled) rows delete, re-arming the breach.
Events only: notifications live in a later module.

## Testing

- `modules/inventory/tests/` — posting and reversal through the real
  API (receipt/issue/transfer, atomicity, negative refusal with no
  trace, cancel-twice, validation per type, disabled/service/deleted
  masters, warehouse cycles), the hypothesis property suite (200
  randomized receipt/issue/transfer/cancel sequences: Bin equals the
  ledger sum after every step, no negative bin, refused postings leave
  no trace, `rebuild_balances` is exact and repairs corruption),
  concurrent issues on one bin, the route (shapes, 403, foreign-master
  404, disabled-module 404), the service, the reorder job (once per
  breach, re-arms after recovery, skips levels/disabled), the UOM
  feature with and without masterdata, the permission matrix, tenant
  isolation, `on_install`, and the migration-plus-sync upgrade contract.
  Ledger and balance rows stay behind by design (append-only,
  lifecycle-frozen) — teardown deletes drafts and the tenant.
- `db/tests/033_inventory_test.sql` — pgTAP: client
  roles without grants, business-key uniqueness and the entry-type and
  positive-qty checks. Ledger immutability is the kernel's write hook
  (`packages/erp-core/tests/test_document_guards.py`).

## Upgrade notes

`0001` is the whole schema. Later changes are additive-first: new
columns arrive nullable or defaulted, the ledger block is never
reshaped, and the balance unique index is never dropped (the posting
upsert needs it). A new select choice means a new check-constraint
migration — never edit `0001`.
