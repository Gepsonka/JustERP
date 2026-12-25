---
title: "Ledgers"
sidebar_position: 4
---

# Ledgers

**Never store a balance you cannot rebuild.** Stock levels and account
balances are caches derived from append-only entry tables, and a job can
recompute every cache from its entries at any time (`ARCHITECTURE.md`
§20). This page shows how a module declares a ledger, posts to it, and
reverses on cancel. The kernel ships the mechanism only — no stock or
account tables.

## Declare the ledger

An entity with a `ledger` block is an **entry table**: one row per
posting, never updated or deleted. The block names the **dimensions** the
balance cache is keyed by and the numeric **amounts** summed into it:

```yaml
# modules/inventory/metadata/entities/stock_entry.yaml
entity: StockEntry
module: inventory
table: inventory.stock_entry
label: Stock Entry
ledger:
  dimensions: [warehouse, item]
  amounts: [qty]
  allow_negative: false # default; a posting that would drive a balance below zero is refused
fields:
  - name: warehouse
    type: link
    target: inventory.Warehouse
  - name: item
    type: link
    target: inventory.Item
  - name: qty
    type: quantity
```

Rules the sync validates (and the compiler re-checks against the final
field list, so a patch that drops a dimension fails the compile):

- `dimensions` and `amounts` are non-empty lists of declared column fields;
  amounts must be numeric (`int`, `decimal`, `currency`, `percent`,
  `quantity`); no field serves as both.
- `source_entity`, `source_id`, `reversal_of` and `is_reversal` are
  reserved for the posting links and cannot be declared as fields.
- A ledger is never `submittable`, a `singleton`, or a child table: entries
  carry no lifecycle of their own — the source document that posted them
  does.

## Wire the tables

Ledger tables are not generated from the metadata yet (planned, issue #365).
Until they are, write the migrations of a module with a `ledger` entity by hand
and add the module to `HAND_WRITTEN_MODULES` in
`tools/erp-cli/src/erp_cli/schema.py`, so that `erp db check` does not compare
it. The migration creates **two** tables. The entry table goes through
the ledger helper (standard columns, unique `(tenant_id, id)`, engine grants, audit
trigger and posting-link columns). Declaring `ledger` in the entity YAML
makes the rows append-only: the kernel's ledger rule (a write hook,
`erp_core.kernel.document_guards`) rejects every `UPDATE` and `DELETE`
through the data layer:

```sql
select core.create_entity_table('inventory', 'stock_entry', false);

alter table inventory.stock_entry
  add column warehouse uuid not null,
  add column item uuid not null,
  add column qty numeric not null;

select core.apply_ledger_standards('inventory', 'stock_entry');
```

The generated `<table>_balance` cache is an ordinary entity table — the
posting service and the rebuild job write it, so it is **not** a ledger
entity — with one row per dimension combination plus the unique
constraint the upsert needs:

```sql
select core.create_entity_table('inventory', 'stock_entry_balance', false);

alter table inventory.stock_entry_balance
  add column warehouse uuid not null,
  add column item uuid not null,
  add column qty numeric not null default 0;

create unique index uq_stock_entry_balance_dims
  on inventory.stock_entry_balance (tenant_id, warehouse, item);
```

## Post entries

`erp_core.ledger.post_entries` is the single write path. It validates
every line against the declared dimensions and amounts, serialises
concurrent postings on the same dimension with a per-dimension advisory
lock, refuses negative balances (unless the entity sets
`allow_negative: true`), then inserts the rows and moves the balance
cache in the same transaction:

```python
from erp_core.ledger import LedgerEntry, post_entries

await post_entries(
    connection,
    tenant_id=tenant_id,
    entity_key="inventory.StockEntry",
    source_entity="inventory.StockEntry",
    source_id=document_id,
    entries=[
        LedgerEntry(
            dimensions={"warehouse": warehouse_id, "item": item_id},
            amounts={"qty": 5},
        )
    ],
)
```

Post once per source document. The generic resource API refuses writes on
ledger entities with a 400 (`reject_ledger_write`); reads stay open so
auditors can list and inspect entries.

## Voucher details (`extra`)

Some ledgers carry per-row details beyond dimensions and amounts — the
general ledger's posting date, currency and party (issue #59). Declare
them as ordinary stored-column fields on the entry entity; they travel
on `LedgerEntry` as `extra`, ride the INSERT in the same transaction,
are copied onto reversals, and never enter the balance cache (which sums
the declared amounts per dimension only):

```python
from erp_core.ledger import LedgerEntry, post_entries

await post_entries(
    connection,
    tenant_id=tenant_id,
    entity_key="accounting.GLEntry",
    source_entity="accounting.JournalEntry",
    source_id=document_id,
    entries=[
        LedgerEntry(
            dimensions={"account": account_id},
            amounts={"debit": 100, "credit": 0},
            extra={"posting_date": posting_date, "remarks": "year-end"},
        )
    ],
)
```

Rules: extra keys must name declared stored-column fields that are
neither dimensions, amounts nor posting links (anything else is a 400);
field types need a mappable column cast (`link`, `date`, `int`,
`decimal` and the other stored scalar types — `table`/`computed`
fields have no column to write, so they fail at spec time with the fix).
The migration must create every declared field as a real column, or the
post fails naming the migration (see the stock wiring above). Ledgers
without extra fields post exactly as before — `extra` defaults empty
and the stock ledger resolves zero extra columns.

## Reverse on cancel

Cancelling the source document appends reversal entries — negated amounts,
linked to the originals — never an `UPDATE`:

```python
from erp_core.ledger import reverse_entries

await reverse_entries(
    connection,
    tenant_id=tenant_id,
    source_entity="inventory.StockEntry",
    source_id=document_id,
)
```

Reversing twice returns the existing reversal unchanged (idempotent); a
source with no entries in the tenant reads as not found. A reversal that
would drive a balance below zero is refused just like a posting.

## Rebuild the cache

`ledger.rebuild_balances` (also the nightly `ledger.rebuild_balances`
worker job) recomputes every balance cache from its entries: missing rows
are inserted, changed rows corrected, cache rows with no entries behind
them removed. It reports drift per ledger:

```python
from erp_core.ledger import rebuild_balances

report = await rebuild_balances(connection, tenant_id=tenant_id)
assert report.fixed == 0  # the cache already matches the entries
```

The job only ever writes balance tables, never ledger rows. See the
[ledger runbook](/internal/runbooks/ledgers) for operating the rebuild.
