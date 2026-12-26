-- pgTAP: Purchasing module tables (issue #49, ARCHITECTURE.md §6.4, §22).
--
-- Supplier, Purchase Order (+ child lines), Purchase Receipt (+ child
-- lines): no RLS, tenant isolation holds through
-- the engine, client roles hold no grants on business tables, and
-- the business rules hold (supplier name unique per tenant, order
-- status choices, positive line quantities, 0-100 tax rates).
begin;
select plan(22);

select has_schema('purchasing', 'purchasing schema exists');
select has_table('purchasing', 'supplier', 'supplier table exists');
select has_table('purchasing', 'purchase_order', 'purchase order table exists');
select has_table('purchasing', 'purchase_order_line', 'purchase order line table exists');
select has_table('purchasing', 'purchase_receipt', 'purchase receipt table exists');
select has_table('purchasing', 'purchase_receipt_line', 'purchase receipt line table exists');


select ok(not has_table_privilege('public', 'purchasing.supplier',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on purchasing.supplier');
select ok(not has_table_privilege('public', 'purchasing.purchase_order',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on purchasing.purchase_order');
select ok(not has_table_privilege('public', 'purchasing.purchase_receipt',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on purchasing.purchase_receipt');

-- Supplier name stays unique per tenant (soft-deleted rows stay out).
select has_index('purchasing', 'supplier', 'uq_supplier_tenant_id_supplier_name',
  'supplier name uniqueness index exists');

-- Every tenant insert defaults through the engine role.
select lives_ok(
  $$insert into purchasing.supplier (id, tenant_id, name, supplier_name, owner_id, created_by, modified_by)
     values ('66666666-6666-6666-6666-666666666666',
             '44444444-4444-4444-4444-444444444444', 'SUP-T34-1', 'Tap Supply',
             '44444444-4444-4444-4444-444444444444',
             '44444444-4444-4444-4444-444444444444',
             '44444444-4444-4444-4444-444444444444')$$,
  'supplier insert lives with engine defaults (currency USD, enabled)');

select is(
  (select currency_code from purchasing.supplier
    where tenant_id = '44444444-4444-4444-4444-444444444444' and name = 'SUP-T34-1'),
  'USD', 'currency defaults to USD');

select is(
  (select disabled from purchasing.supplier
    where tenant_id = '44444444-4444-4444-4444-444444444444' and name = 'SUP-T34-1'),
  false, 'supplier starts enabled');

select throws_ok(
  $$insert into purchasing.supplier (tenant_id, name, supplier_name, owner_id, created_by, modified_by)
     values ('44444444-4444-4444-4444-444444444444', 'SUP-T34-2', 'Tap Supply',
             '44444444-4444-4444-4444-444444444444',
             '44444444-4444-4444-4444-444444444444',
             '44444444-4444-4444-4444-444444444444')$$,
  '23505'::char(5), null::text, 'duplicate supplier name rejected per tenant');

select throws_ok(
  $$insert into purchasing.purchase_order (tenant_id, name, supplier, order_date, status,
                                            owner_id, created_by, modified_by)
     values ('44444444-4444-4444-4444-444444444444', 'PUR-T34-1',
             '66666666-6666-6666-6666-666666666666', '2026-03-01', 'Flying',
             '44444444-4444-4444-4444-444444444444',
             '44444444-4444-4444-4444-444444444444',
             '44444444-4444-4444-4444-444444444444')$$,
  '23514'::char(5), null::text, 'bad order status rejected by the check');

select lives_ok(
  $$insert into purchasing.purchase_order (id, tenant_id, name, supplier, order_date,
                                            owner_id, created_by, modified_by)
     values ('77777777-7777-7777-7777-777777777777',
             '44444444-4444-4444-4444-444444444444', 'PUR-T34-2',
             '66666666-6666-6666-6666-666666666666', '2026-03-01',
             '44444444-4444-4444-4444-444444444444',
             '44444444-4444-4444-4444-444444444444',
             '44444444-4444-4444-4444-444444444444')$$,
  'order insert lives with engine defaults (status Draft)');

select is(
  (select status from purchasing.purchase_order
    where tenant_id = '44444444-4444-4444-4444-444444444444' and name = 'PUR-T34-2'),
  'Draft', 'order status defaults to Draft');

select throws_ok(
  $$insert into purchasing.purchase_order_line
       (tenant_id, parent_id, parent_field, idx, item, qty, owner_id, created_by, modified_by)
     select '44444444-4444-4444-4444-444444444444', id, 'lines', 0,
            '55555555-5555-5555-5555-555555555555', 0,
            '44444444-4444-4444-4444-444444444444',
            '44444444-4444-4444-4444-444444444444',
            '44444444-4444-4444-4444-444444444444'
       from purchasing.purchase_order
       where tenant_id = '44444444-4444-4444-4444-444444444444' and name = 'PUR-T34-2'$$,
  '23514'::char(5), null::text, 'non-positive order line qty rejected by the check');

select throws_ok(
  $$insert into purchasing.purchase_order_line
       (tenant_id, parent_id, parent_field, idx, item, qty, tax_rate,
        owner_id, created_by, modified_by)
     select '44444444-4444-4444-4444-444444444444', id, 'lines', 0,
            '55555555-5555-5555-5555-555555555555', 2, 101,
            '44444444-4444-4444-4444-444444444444',
            '44444444-4444-4444-4444-444444444444',
            '44444444-4444-4444-4444-444444444444'
       from purchasing.purchase_order
       where tenant_id = '44444444-4444-4444-4444-444444444444' and name = 'PUR-T34-2'$$,
  '23514'::char(5), null::text, 'out-of-range order line tax rate rejected by the check');

-- An order needs its supplier (required in the metadata).
select throws_ok(
  $$insert into purchasing.purchase_order (tenant_id, name, order_date)
     values ('44444444-4444-4444-4444-444444444444', 'PUR-T34-3', '2026-03-01')$$,
  '23502'::char(5), null::text, 'an order without a supplier is rejected');

insert into inventory.warehouse (id, tenant_id, name, warehouse_name)
  values ('88888888-8888-8888-8888-888888888888',
    '44444444-4444-4444-4444-444444444444', 'WH-T34-1', 'Tap Warehouse');
select lives_ok(
  $$insert into purchasing.purchase_receipt
       (tenant_id, name, supplier, purchase_order, posting_date, warehouse,
        owner_id, created_by, modified_by)
     values ('44444444-4444-4444-4444-444444444444', 'PUR-T34-R1',
             '66666666-6666-6666-6666-666666666666',
             '77777777-7777-7777-7777-777777777777',
             '2026-03-05', '88888888-8888-8888-8888-888888888888',
             '44444444-4444-4444-4444-444444444444',
             '44444444-4444-4444-4444-444444444444',
             '44444444-4444-4444-4444-444444444444')$$,
  'receipt insert lives with engine defaults');

select throws_ok(
  $$insert into purchasing.purchase_receipt_line
       (tenant_id, parent_id, parent_field, idx, item, qty, purchase_order_line,
        owner_id, created_by, modified_by)
     select '44444444-4444-4444-4444-444444444444', id, 'lines', 0,
            '55555555-5555-5555-5555-555555555555', -1, '99999999-9999-9999-9999-999999999999',
            '44444444-4444-4444-4444-444444444444',
            '44444444-4444-4444-4444-444444444444',
            '44444444-4444-4444-4444-444444444444'
       from purchasing.purchase_receipt
       where tenant_id = '44444444-4444-4444-4444-444444444444' and name = 'PUR-T34-R1'$$,
  '23514'::char(5), null::text, 'non-positive receipt line qty rejected by the check');

select * from finish();
rollback;
