-- pgTAP: child-table lifecycle backstop (ARCHITECTURE.md §6.2, §11; issue #24).
--
-- The `child_lifecycle_immutable` trigger on every child entity table is the
-- database backstop behind the API child flows: child rows resolve their
-- parent through the metadata catalog and accept writes only while the
-- parent is a draft (docstatus 0). Orphan rows are rejected, and tables with
-- no catalog mapping stay permissive. Run with `supabase test db`.
begin;
select plan(15);

-- Catalog fixture: a parent with a `table` field targeting the child.
insert into meta.entity (key, module, table_name, label, is_child, definition)
values
  ('tst.KidOrder', 'tst', 'tst.kid_order', 'Kid Order', false,
   '{"entity": "KidOrder", "fields": [{"name": "items", "type": "table", "target": "tst.KidOrderItem"}]}'),
  ('tst.KidOrderItem', 'tst', 'tst.kid_order_item', 'Kid Order Item', true,
   '{"entity": "KidOrderItem", "fields": []}');

create schema if not exists tst;
select core.create_entity_table('tst', 'kid_order', false);
select core.create_entity_table('tst', 'kid_order_item', true);

-- Guard wiring.
select has_trigger('tst', 'kid_order', 'lifecycle_immutable',
  'parent table carries the lifecycle trigger');
select has_trigger('tst', 'kid_order_item', 'child_lifecycle_immutable',
  'child table carries the child lifecycle trigger');
select ok(
  not has_function_privilege('anon', 'core.enforce_child_parent_lifecycle()', 'execute'),
  'anon cannot execute the child lifecycle guard');

-- RLS as the engine role, like the API path.
grant usage on schema extensions to erp_engine; -- pgTAP functions; rolled back with the test
set local role erp_engine;
select set_config('app.tenant_id', '00000000-0000-0000-0000-0000000000c1', true);
select set_config('app.user_id', '00000000-0000-0000-0000-0000000000c2', true);

insert into tst.kid_order (tenant_id, name) values ('00000000-0000-0000-0000-0000000000c1', 'KO-1');

-- Draft parents accept the full child lifecycle.
insert into tst.kid_order_item (tenant_id, parent_id, parent_field, idx)
  values ('00000000-0000-0000-0000-0000000000c1',
          (select id from tst.kid_order where name = 'KO-1'), 'items', 0);
select is(
  (select count(*)::int from tst.kid_order_item where parent_field = 'items'), 1,
  'draft parent accepts child inserts');
update tst.kid_order_item set idx = 1 where parent_field = 'items';
select is(
  (select idx::int from tst.kid_order_item where parent_field = 'items'), 1,
  'draft parent accepts child updates');
delete from tst.kid_order_item where parent_field = 'items';
select is(
  (select count(*)::int from tst.kid_order_item where parent_field = 'items'), 0,
  'draft parent accepts child deletes');

-- Orphan rows are rejected even for drafts.
select throws_ok(
  $$insert into tst.kid_order_item (tenant_id, parent_id, parent_field, idx)
    values ('00000000-0000-0000-0000-0000000000c1', '00000000-0000-0000-0000-000000000099', 'items', 0)$$,
  '23503'::char(5), null::text, 'orphan child row is rejected');

-- A parent hidden by RLS (another tenant) reads as missing, not leaked.
select set_config('app.tenant_id', '00000000-0000-0000-0000-0000000000d1', true);
insert into tst.kid_order (id, tenant_id, name)
  values ('00000000-0000-0000-0000-0000000000d2', '00000000-0000-0000-0000-0000000000d1', 'KO-FOREIGN');
select set_config('app.tenant_id', '00000000-0000-0000-0000-0000000000c1', true);
select throws_ok(
  $$insert into tst.kid_order_item (tenant_id, parent_id, parent_field, idx)
    values ('00000000-0000-0000-0000-0000000000c1', '00000000-0000-0000-0000-0000000000d2', 'items', 0)$$,
  '23503'::char(5), null::text, 'child row cannot attach across tenants');

-- Re-arm one child row, then submit the parent.
insert into tst.kid_order_item (tenant_id, parent_id, parent_field, idx)
  values ('00000000-0000-0000-0000-0000000000c1',
          (select id from tst.kid_order where name = 'KO-1'), 'items', 0);
update tst.kid_order set docstatus = 1 where name = 'KO-1';

-- Submitted parents freeze their child rows.
select throws_ok(
  $$insert into tst.kid_order_item (tenant_id, parent_id, parent_field, idx)
    values ('00000000-0000-0000-0000-0000000000c1',
            (select id from tst.kid_order where name = 'KO-1'), 'items', 1)$$,
  'P0001'::char(5), null::text, 'submitted: child insert is rejected');
select throws_ok(
  $$update tst.kid_order_item set idx = 2 where parent_field = 'items'$$,
  'P0001'::char(5), null::text, 'submitted: child update is rejected');
select throws_ok(
  $$delete from tst.kid_order_item where parent_field = 'items'$$,
  'P0001'::char(5), null::text, 'submitted: child delete is rejected');

-- Cancelled parents stay frozen.
update tst.kid_order set docstatus = 2 where name = 'KO-1';
select throws_ok(
  $$insert into tst.kid_order_item (tenant_id, parent_id, parent_field, idx)
    values ('00000000-0000-0000-0000-0000000000c1',
            (select id from tst.kid_order where name = 'KO-1'), 'items', 1)$$,
  'P0001'::char(5), null::text, 'cancelled: child insert is rejected');
select throws_ok(
  $$delete from tst.kid_order_item where parent_field = 'items'$$,
  'P0001'::char(5), null::text, 'cancelled: child delete is rejected');

-- Cross-tenant RLS still applies to child rows.
select set_config('app.tenant_id', '00000000-0000-0000-0000-0000000000d1', true);
select is((select count(*)::int from tst.kid_order_item)::int, 0,
  'another tenant sees no child rows');

-- Scratch tables without a catalog mapping stay permissive (mid-install).
reset role;
select core.create_entity_table('tst', 'loose_item', true);
set local role erp_engine;
select set_config('app.tenant_id', '00000000-0000-0000-0000-0000000000c1', true);
select set_config('app.user_id', '00000000-0000-0000-0000-0000000000c2', true);
select lives_ok(
  $$insert into tst.loose_item (tenant_id, parent_id, parent_field)
    values ('00000000-0000-0000-0000-0000000000c1', '00000000-0000-0000-0000-000000000098', 'items')$$,
  'uncatalogued child table stays permissive');

select * from finish();
rollback;
