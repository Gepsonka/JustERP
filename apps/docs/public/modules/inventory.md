---
title: Inventory
sidebar_position: 3
---

The Inventory module (`inventory`, version 0.1.0) tracks what you have
and where: items, warehouses, stock entries, live balances and the
append-only stock ledger behind them. When enabled, an **Inventory**
section appears in the sidebar with Items, Warehouses, Stock Entries,
Stock Balance and Stock Ledger.

Record names are assigned automatically (`ITEM-00001`, `WH-00001`,
`STE-2026-00001`, and so on).

## The records

### Item

What you stock or sell (`ITEM-00001`, …): a code (unique, the business
key), a name, an optional description, a UOM code (`PCS`, `kg` — plain
text, validated against Master data units only when that module is
enabled), and two flags: **Stock item** (off for services, which never
post to the ledger) and **Disabled** (disabled items cannot move stock).
**Reorder level** and **Reorder quantity** drive the nightly reorder
check below.

### Warehouse

Where stock lives (`WH-00001`, …): a name (unique), an optional parent
warehouse for the tree (loops are refused), an optional company, and a
**Disabled** flag (disabled warehouses cannot receive or issue stock).
The first warehouse, **Main**, is created for you; rename it or add
more whenever you need them.

### Stock Entry

The stock movement document (`STE-2026-00001`, …): a type — **Receipt**
(stock in), **Issue** (stock out) or **Transfer** (between warehouses)
— a posting date, remarks, and the movement lines. Each line names an
item, a quantity (always positive) and the warehouses: receipts need a
target, issues a source, transfers both (and different).

Entries start as drafts: edit and delete freely. **Submit** posts the
movement to the stock ledger — receipts add, issues subtract, transfers
move atomically — and freezes the document. A submit that would drive
any balance below zero is refused with a clear error and posts nothing.
**Cancel** appends reversing entries (never edits) and unfreezes nothing:
amend the cancelled entry to try again. Cancelling a receipt whose stock
already left is refused, so the books can never show negative stock.

### Stock Balance (Bin)

The live balance per warehouse and item, rebuilt from the ledger — never
stored anywhere else, so it is always right. Read-only: submit and
cancel entries to change it, and run the nightly rebuild if you suspect
drift (it reports every repair).

### Stock Ledger

The append-only history of every posting and reversal, for auditors.
Entries are written only by submitting and cancelling Stock Entries —
never edited or deleted.

## Reorder check

Every night the module compares each balance against its item's reorder
level and emits a `inventory.stock.below_reorder` event for every bin
below it — once per breach, until the balance recovers above the level.
Notifications are a separate module; the event is the handoff.

## What you can do

- **List** items, warehouses, entries, balances and ledger rows: search
  by code or name, filter by type, UOM or date, sort any standard
  column, page through 20 at a time.
- **Create** any record with the list's **New** button — only the code
  or name (and the entry type, date and lines) is required.
- **Submit** a Stock Entry to post it, **Cancel** to reverse it.
- **Comment and @mention** colleagues on the Activity panel; the full
  history of each record is there too.
- **Add custom fields** (Tenant Admin) with Customize, exactly as
  described in [Custom fields](../administration/custom-fields.md).

## Who can do what

- **Tenant Admin** — everything except editing balances and the ledger
  (nobody can: they rebuild from postings).
- **Stock Manager** — as Tenant Admin: read, create, edit, delete,
  submit and cancel everything, plus export and print.
- **Stock User** — read everything, create Stock Entries, edit their own
  drafts and submit them. Cancelling and master-data edits stay with the
  managers.

## Demo data

A demo tenant starts with four items (three stock items plus a service),
a **Finished Goods** warehouse next to the default **Main**, and one
draft receipt. Open the receipt, add lines against the demo masters and
submit it to see the balances move.
