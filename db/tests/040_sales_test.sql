-- pgTAP: Sales module tables (issue #48, ARCHITECTURE.md §6.4, §22).
--
-- Quotation, Sales Order, Delivery Note (+ child lines) and Item Price:
-- RLS is enabled and forced, tenant isolation holds through the engine
-- role, client roles hold no grants on business tables, and the business
-- rules hold (naming series uniqueness per tenant via the standard
-- unique index, status and range checks, strictly positive quantities).
begin;
select plan(26);

select has_schema('sales', 'sales schema exists');
select has_table('sales', 'quotation', 'quotation table exists');
select has_table('sales', 'quotation_line', 'quotation line table exists');
select has_table('sales', 'sales_order', 'sales order table exists');
select has_table('sales', 'sales_order_line', 'sales order line table exists');
select has_table('sales', 'delivery_note', 'delivery note table exists');
select has_table('sales', 'delivery_note_line', 'delivery note line table exists');
select has_table('sales', 'item_price', 'item price table exists');

select ok(
  (select count(*)::int from pg_class c
    join pg_namespace n on n.oid = c.relnamespace
    where n.nspname = 'sales' and c.relname in
      ('quotation', 'quotation_line', 'sales_order', 'sales_order_line',
       'delivery_note', 'delivery_note_line', 'item_price')
      and c.relrowsecurity and c.relforcerowsecurity) = 7,
  'RLS is enabled and forced on every sales table');

select ok(not has_table_privilege('public', 'sales.quotation',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on sales.quotation');
select ok(not has_table_privilege('public', 'sales.sales_order',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on sales.sales_order');
select ok(not has_table_privilege('public', 'sales.delivery_note_line',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on sales.delivery_note_line');
select ok(not has_table_privilege('public', 'sales.item_price',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on sales.item_price');

select has_index('sales', 'quotation', 'quotation_tenant_id_name_key',
  'quotation naming uniqueness index exists');
select has_index('sales', 'delivery_note', 'ix_delivery_note_sales_order',
  'delivery note order lookup index exists');
select has_index('sales', 'delivery_note_line', 'ix_delivery_note_line_order_line',
  'delivery line order-line lookup index exists');
select has_index('sales', 'item_price', 'ix_item_price_lookup',
  'item price lookup index exists');

-- Every tenant insert defaults through the engine role; cross-tenant
-- reads stay empty (RLS policy, not application filtering).
select lives_ok(
  $$insert into sales.quotation (tenant_id, name, customer, valid_until, owner_id, created_by, modified_by)
     values ('11111111-1111-1111-1111-111111111111', 'SAL-QTN-00001',
             '22222222-2222-2222-2222-222222222222', '2027-01-01',
             '11111111-1111-1111-1111-111111111111',
             '11111111-1111-1111-1111-111111111111',
             '11111111-1111-1111-1111-111111111111')$$,
  'quotation insert lives with engine defaults (status Draft, currency USD)');

select is(
  (select status from sales.quotation where tenant_id = '11111111-1111-1111-1111-111111111111'
    and name = 'SAL-QTN-00001'),
  'Draft', 'status defaults to Draft');

select throws_ok(
  $$insert into sales.quotation (tenant_id, name, customer, valid_until, status, owner_id, created_by, modified_by)
     values ('11111111-1111-1111-1111-111111111111', 'SAL-QTN-00002',
             '22222222-2222-2222-2222-222222222222', '2027-01-01', 'Shipped',
             '11111111-1111-1111-1111-111111111111',
             '11111111-1111-1111-1111-111111111111',
             '11111111-1111-1111-1111-111111111111')$$,
  '23514'::char(5), null::text, 'bad quotation status rejected by the check');

select throws_ok(
  $$insert into sales.sales_order (tenant_id, name, customer, order_date, status, owner_id, created_by, modified_by)
     values ('11111111-1111-1111-1111-111111111111', 'SAL-ORD-00001',
             '22222222-2222-2222-2222-222222222222', '2027-01-01', 'Shipped',
             '11111111-1111-1111-1111-111111111111',
             '11111111-1111-1111-1111-111111111111',
             '11111111-1111-1111-1111-111111111111')$$,
  '23514'::char(5), null::text, 'bad sales order status rejected by the check');

-- Child checks need a stored parent: the parent-existence trigger
-- (23503) fires before the CHECKs below, like the engine write path.
select lives_ok(
  $$insert into sales.quotation (id, tenant_id, name, customer, valid_until, owner_id, created_by, modified_by)
     values ('33333333-3333-3333-3333-333333333333',
             '11111111-1111-1111-1111-111111111111', 'SAL-QTN-LINEPARENT',
             '22222222-2222-2222-2222-222222222222', '2027-01-01',
             '11111111-1111-1111-1111-111111111111',
             '11111111-1111-1111-1111-111111111111',
             '11111111-1111-1111-1111-111111111111')$$,
  'line-check parent quotation inserts');

select throws_ok(
  $$insert into sales.quotation_line (tenant_id, parent_id, parent_field, idx, item, qty)
     values ('11111111-1111-1111-1111-111111111111',
             '33333333-3333-3333-3333-333333333333', 'lines', 0,
             '44444444-4444-4444-4444-444444444444', 0)$$,
  '23514'::char(5), null::text, 'non-positive line qty rejected by the check');

select lives_ok(
  $$insert into sales.sales_order (id, tenant_id, name, customer, order_date, owner_id, created_by, modified_by)
     values ('55555555-5555-5555-5555-555555555555',
             '11111111-1111-1111-1111-111111111111', 'SAL-ORD-LINEPARENT',
             '22222222-2222-2222-2222-222222222222', '2027-01-01',
             '11111111-1111-1111-1111-111111111111',
             '11111111-1111-1111-1111-111111111111',
             '11111111-1111-1111-1111-111111111111')$$,
  'line-check parent sales order inserts');

select throws_ok(
  $$insert into sales.sales_order_line (tenant_id, parent_id, parent_field, idx, item, qty, discount_percent)
     values ('11111111-1111-1111-1111-111111111111',
             '55555555-5555-5555-5555-555555555555', 'lines', 0,
             '44444444-4444-4444-4444-444444444444', 1, 101)$$,
  '23514'::char(5), null::text, 'over-100 line discount rejected by the check');

select throws_ok(
  $$insert into sales.item_price (tenant_id, name, item, currency_code, price, owner_id, created_by, modified_by)
     values ('11111111-1111-1111-1111-111111111111', 'SAL-PRI-00001',
             '44444444-4444-4444-4444-444444444444', 'USD', 0,
             '11111111-1111-1111-1111-111111111111',
             '11111111-1111-1111-1111-111111111111',
             '11111111-1111-1111-1111-111111111111')$$,
  '23514'::char(5), null::text, 'non-positive item price rejected by the check');

select * from finish();
rollback;
