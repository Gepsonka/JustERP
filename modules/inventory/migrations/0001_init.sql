-- Inventory module storage (issue #50, ARCHITECTURE.md §6, §20).
--
-- Strict absence: everything the optional `inventory` module needs lives
-- here in its own migration under schema `inventory` — never in the
-- platform migrations. Item, Warehouse, StockEntry (+ its child
-- StockEntryLine) are ordinary metadata-driven entities. The stock
-- ledger is the append-only `stock_ledger_entry` table wired through
-- `core.apply_ledger_standards` (forced RLS, tenant isolation, engine
-- grants, audit trigger, posting-link columns, and the ledger_immutable
-- trigger that rejects UPDATE and DELETE for every role), with the
-- generated `stock_ledger_entry_balance` cache exposed as the read-only
-- `inventory.Bin` entity. `inventory.reorder_state` is engine-internal
-- (no metadata entity, like the webhook secrets): the reorder job tracks
-- open below-reorder breaches there so each breach emits exactly one
-- event until the balance recovers.
--
-- Forward-only: created through `core.create_entity_table` so standard
-- columns, indexes, RLS, grants and the audit trigger stay consistent.

create schema if not exists inventory;

-- Item: the business key is the code (unique per tenant; soft-deleted
-- rows stay out so re-adding a removed code never conflicts). `uom` is
-- a plain text code — never a link: masterdata is an optional `uses`
-- feature, not a dependency (§9.12). Balances are quantities in the
-- stock UOM; the submit path validates the code against
-- `masterdata.Uom` only when that module is enabled.
select core.create_entity_table('inventory', 'item', false);

alter table inventory.item
  add column item_code text not null,
  add column item_name text not null,
  add column description text,
  add column uom text,
  add column is_stock_item boolean not null default true,
  add column reorder_level numeric,
  add column reorder_qty numeric,
  add column disabled boolean not null default false;

create unique index if not exists uq_item_tenant_id_code
  on inventory.item (tenant_id, item_code)
  where deleted_at is null;

-- Warehouse: the business key is the name (unique per tenant).
-- `parent_warehouse` builds a tree (cycles refused by the write path),
-- `company` optionally links the kernel's `core.company`.
select core.create_entity_table('inventory', 'warehouse', false);

alter table inventory.warehouse
  add column warehouse_name text not null,
  add column parent_warehouse uuid,
  add column company uuid,
  add column disabled boolean not null default false;

create unique index if not exists uq_warehouse_tenant_id_name
  on inventory.warehouse (tenant_id, warehouse_name)
  where deleted_at is null;

create index if not exists ix_warehouse_parent
  on inventory.warehouse (tenant_id, parent_warehouse);

-- Stock Entry: the submittable document. The type and posting date are
-- required; line rules (receipt needs a target, issue a source,
-- transfer both and different) are enforced by the submit path, which
-- posts the ledger entries in the same transaction.
select core.create_entity_table('inventory', 'stock_entry', false);

alter table inventory.stock_entry
  add column entry_type text not null
    constraint ck_stock_entry_type
    check (entry_type in ('Receipt', 'Issue', 'Transfer')),
  add column posting_date date not null,
  add column remarks text;

-- Stock Entry lines: a child table (`is_child`), written only through
-- the parent's `lines` field and frozen once submitted by the child
-- lifecycle guard. Quantities are strictly positive stock movements in
-- the item's stock UOM.
select core.create_entity_table('inventory', 'stock_entry_line', true);

alter table inventory.stock_entry_line
  add column item uuid not null,
  add column qty numeric not null
    constraint ck_stock_entry_line_qty_positive check (qty > 0),
  add column source_warehouse uuid,
  add column target_warehouse uuid;

create index if not exists ix_stock_entry_line_item
  on inventory.stock_entry_line (tenant_id, item);

-- Stock ledger entries: the append-only ledger. Dimensions are
-- (warehouse, item), the amount is qty; negative balances are refused
-- by the posting service (`allow_negative: false`). No direct writes:
-- the service is the only write path, cancellations append reversals.
select core.create_entity_table('inventory', 'stock_ledger_entry', false);

alter table inventory.stock_ledger_entry
  add column warehouse uuid not null,
  add column item uuid not null,
  add column qty numeric not null;

select core.apply_ledger_standards('inventory', 'stock_ledger_entry');

create index if not exists ix_stock_ledger_entry_dims
  on inventory.stock_ledger_entry (tenant_id, warehouse, item);

-- Bin: the generated balance cache of the stock ledger, exposed as the
-- read-only `inventory.Bin` entity. An ordinary entity table (no ledger
-- trigger: the posting service and the rebuild job write it) with one
-- row per (warehouse, item) combination.
select core.create_entity_table('inventory', 'stock_ledger_entry_balance', false);

alter table inventory.stock_ledger_entry_balance
  add column warehouse uuid not null,
  add column item uuid not null,
  add column qty numeric not null default 0;

create unique index if not exists uq_stock_ledger_entry_balance_dims
  on inventory.stock_ledger_entry_balance (tenant_id, warehouse, item);

-- Reorder state: one row per open below-reorder breach. Engine-internal
-- (no metadata entity): the generic read API never sees it. The
-- reorder job inserts on breach (emitting
-- `inventory.stock.below_reorder` once through the outbox) and deletes
-- on recovery, so the next breach emits again.
create table if not exists inventory.reorder_state (
  tenant_id uuid not null,
  item_id uuid not null,
  warehouse_id uuid not null,
  bin_qty numeric not null,
  reorder_level numeric not null,
  detected_at timestamptz not null default now(),
  constraint pk_reorder_state primary key (tenant_id, item_id, warehouse_id)
);

alter table inventory.reorder_state enable row level security;
alter table inventory.reorder_state force row level security;
drop policy if exists tenant_isolation on inventory.reorder_state;
create policy tenant_isolation on inventory.reorder_state
  using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
  with check (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);

grant usage on schema inventory to erp_engine;
grant select, insert, update, delete on inventory.reorder_state to erp_engine;
revoke all on inventory.reorder_state from public, anon, authenticated;

create index if not exists ix_reorder_state_tenant
  on inventory.reorder_state (tenant_id);
