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

```python
# modules/inventory/src/erp_inventory/definitions/stock_entry.py
from erp_core.definitions import Entity, Ledger, Link, Quantity


class StockEntry(Entity):
    table = "inventory.stock_entry"
    # Without `allow_negative=True` a posting that would drive a balance below zero is refused.
    ledger = Ledger(dimensions=["warehouse", "item"], amounts=["qty"])

    warehouse = Link("inventory.Warehouse")
    item = Link("inventory.Item")
    qty = Quantity()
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

## The two tables

The `ledger` block is all a module writes. `erp db revision` generates both
tables from it ([migrations](definition.md#migrations-migrationssql)):

- **The entry table** is the entity's table: its fields, plus the posting links
  `source_entity`, `source_id`, `reversal_of` (a foreign key to the entry it
  cancels) and `is_reversal`, with their indexes. The entity's `checks` and
  `indexes` may use the posting links. Declaring `ledger` also makes the rows
  append-only: the kernel's ledger rule (a write hook,
  `erp_core.kernel.document_guards`) rejects every `UPDATE` and `DELETE`
  through the data layer.
- **The balance cache**, `<table>_balance`, has one row per combination of
  dimensions: the dimensions (`NOT NULL`, with the same links), the amounts
  (`NOT NULL DEFAULT 0`) and a unique index over the dimensions. The posting
  service and the rebuild job write it.

To show balances to users, add an entity on the cache table with read-only
grants, as `inventory.Bin` does. It picks which columns to show and how; it
cannot add or change one, because the ledger decides the shape. Keys that shape a
table or a column (`unique`, `default`, `column`, `checks`, `singleton`, ...) are
refused there. Take care that `table` names the ledger's own table plus
`_balance`: with any other name it is an ordinary table that nothing fills.

```python
# modules/inventory/src/erp_inventory/definitions/bin.py
from erp_core.definitions import Entity, Link, Quantity


class Bin(Entity):
    table = "inventory.stock_entry_balance"  # <table of the ledger above>_balance

    warehouse = Link("inventory.Warehouse", read_only=True)
    item = Link("inventory.Item", read_only=True)
    qty = Quantity(read_only=True)
```

## Post entries

`erp_core.ledger.post_entries` is the single write path. It validates
every line against the declared dimensions and amounts, serialises
concurrent postings on the same dimension with a per-dimension advisory
lock, refuses negative balances (unless the entity sets
`allow_negative=True`), then inserts the rows and moves the balance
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
Ledgers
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
