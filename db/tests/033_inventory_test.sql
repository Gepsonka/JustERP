-- pgTAP: Inventory module tables (issue #50, ARCHITECTURE.md §6.4, §22).
--
-- Item, Warehouse, Stock Entry (+ child lines): no RLS, tenant
-- isolation holds through the engine, client roles
-- hold no grants on business tables, and the business rules hold (unique
-- codes and names per tenant, entry-type and positive-qty checks). The
-- stock ledger entry table carries no trigger (append-only is a kernel
-- write hook, #358); the Bin cache table carries the dimension unique
-- index the posting upsert needs.
begin;
select plan(24);

select has_schema('inventory', 'inventory schema exists');
select has_table('inventory', 'item', 'item table exists');
select has_table('inventory', 'warehouse', 'warehouse table exists');
select has_table('inventory', 'stock_entry', 'stock entry table exists');
select has_table('inventory', 'stock_entry_line', 'stock entry line table exists');
select has_table('inventory', 'stock_ledger_entry', 'stock ledger entry table exists');
select has_table('inventory', 'stock_ledger_entry_balance', 'bin cache table exists');
select has_table('inventory', 'reorder_state', 'reorder state table exists');


select ok(not has_table_privilege('public', 'inventory.item',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on inventory.item');
select ok(not has_table_privilege('public', 'inventory.stock_ledger_entry',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on the ledger table');
select ok(not has_table_privilege('public', 'inventory.stock_ledger_entry_balance',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on the bin cache table');
select ok(not has_table_privilege('public', 'inventory.reorder_state',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on the reorder state table');

-- Business-key uniqueness (soft-deleted rows stay out).
select has_index('inventory', 'item', 'uq_item_tenant_id_item_code',
  'item code uniqueness index exists');
select has_index('inventory', 'warehouse', 'uq_warehouse_tenant_id_warehouse_name',
  'warehouse name uniqueness index exists');

-- Ledger wiring: no trigger guards, posting-link columns,
-- and the balance dimension unique index.
select hasnt_trigger('inventory', 'stock_ledger_entry', 'ledger_immutable',
  'no ledger trigger: a kernel write hook (#358)');
select ok(
  not exists (
    select 1 from pg_trigger
    where tgname = 'lifecycle_immutable'
      and tgrelid = 'inventory.stock_ledger_entry'::regclass
  ),
  'ledger table carries no lifecycle trigger');
select has_column('inventory', 'stock_ledger_entry', 'source_entity',
  'ledger table has source_entity');
select has_column('inventory', 'stock_ledger_entry', 'is_reversal',
  'ledger table has is_reversal');
select has_index('inventory', 'stock_ledger_entry_balance', 'uq_stock_ledger_entry_balance_dims',
  'bin cache dimension uniqueness index exists');

-- Every tenant insert defaults through the engine role; cross-tenant
-- reads are the engine's concern (scoped by tenant_id in Python).
select lives_ok(
  $$insert into inventory.item (tenant_id, name, item_code, item_name, owner_id, created_by, modified_by)
     values ('11111111-1111-1111-1111-111111111111', 'ITEM-00001', 'TAP-1', 'Tap Item',
             '11111111-1111-1111-1111-111111111111',
             '11111111-1111-1111-1111-111111111111',
             '11111111-1111-1111-1111-111111111111')$$,
  'item insert lives with engine defaults');
select throws_ok(
  $$insert into inventory.item (tenant_id, name, item_code, item_name, owner_id, created_by, modified_by)
     values ('11111111-1111-1111-1111-111111111111', 'ITEM-00002', 'TAP-1', 'Tap Dup',
             '11111111-1111-1111-1111-111111111111',
             '11111111-1111-1111-1111-111111111111',
             '11111111-1111-1111-1111-111111111111')$$,
  '23505'::char(5), null::text, 'duplicate item code rejected per tenant');

select throws_ok(
  $$insert into inventory.stock_entry (tenant_id, name, entry_type, posting_date, owner_id, created_by, modified_by)
     values ('11111111-1111-1111-1111-111111111111', 'STE-00001', 'Teleport', '2026-01-01',
             '11111111-1111-1111-1111-111111111111',
             '11111111-1111-1111-1111-111111111111',
             '11111111-1111-1111-1111-111111111111')$$,
  '23514'::char(5), null::text, 'bad entry type rejected by the check');

insert into inventory.stock_entry (id, tenant_id, name, entry_type, posting_date,
    owner_id, created_by, modified_by)
  values ('22222222-2222-2222-2222-222222222222',
    '11111111-1111-1111-1111-111111111111', 'STE-00001', 'Receipt', '2026-01-01',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111',
    '11111111-1111-1111-1111-111111111111');
select throws_ok(
  $$insert into inventory.stock_entry_line (tenant_id, parent_id, parent_field, idx, item, qty)
     values ('11111111-1111-1111-1111-111111111111',
             '22222222-2222-2222-2222-222222222222', 'lines', 0,
             '33333333-3333-3333-3333-333333333333', 0)$$,
  '23514'::char(5), null::text, 'non-positive line qty rejected by the check');

-- Ledger rows post through inserts (append-only is a kernel write hook,
-- #358).

insert into inventory.warehouse (id, tenant_id, name, warehouse_name)
  values ('00000000-0000-0000-0000-00000000003f',
    '00000000-0000-0000-0000-00000000003d', 'WH-T33-1', 'Tap Warehouse');
insert into inventory.item (id, tenant_id, name, item_code, item_name)
  values ('00000000-0000-0000-0000-000000000040',
    '00000000-0000-0000-0000-00000000003d', 'ITEM-T33-1', 'T33-1', 'Tap Item');
insert into inventory.stock_ledger_entry
  (tenant_id, name, warehouse, item, qty, source_entity, source_id)
  values ('00000000-0000-0000-0000-00000000003d', 'SLE-T33-1',
    '00000000-0000-0000-0000-00000000003f', '00000000-0000-0000-0000-000000000040',
    5, 'inventory.StockEntry', '00000000-0000-0000-0000-000000000041');
select is(
  (select count(*) from inventory.stock_ledger_entry
    where tenant_id = '00000000-0000-0000-0000-00000000003d')::int, 1,
  'engine can insert ledger rows');

select * from finish();
rollback;
