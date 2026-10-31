-- pgTAP: index management for sorts, keyset paging and custom-field filters
-- (issue #173, ADR 0006). Uses a scratch tst schema plus throwaway tenants;
-- rolled back at the end so the shared database stays clean.
begin;
select plan(46);

create schema if not exists tst;
select core.create_entity_table('tst', 'idxdoc', false);
select core.create_entity_table('tst', 'idxitem', true);

-- Default access-path indexes from create_entity_table -----------------------
select has_index('tst', 'idxdoc', 'ix_idxdoc_tenant_id', 'parent has tenant scoping index');
select has_index('tst', 'idxdoc', 'ix_idxdoc_tenant_id_id', 'parent has keyset index');
select has_index('tst', 'idxdoc', 'ix_idxdoc_tenant_id_modified', 'parent has default-sort index');
select has_index('tst', 'idxitem', 'ix_idxitem_tenant_id_id', 'child has keyset index');

-- Backfill over existing entity tables (migration 0024) ----------------------
select has_index('core', 'company', 'ix_company_tenant_id_id', 'core.company backfilled keyset index');
select has_index('core', 'company', 'ix_company_tenant_id_modified', 'core.company backfilled default-sort index');
select has_index('core', 'company', 'ix_company_tenant_id_company_name', 'core.company backfilled list-view index');
select has_index('crm', 'customer', 'ix_customer_tenant_id_customer_name', 'crm.customer backfilled list-view index');

-- ensure_field_index ----------------------------------------------------------
alter table tst.idxdoc add column colour text;
select lives_ok(
  $$select core.ensure_field_index('tst', 'idxdoc', 'colour')$$,
  'ensure_field_index creates the per-field index');
select has_index('tst', 'idxdoc', 'ix_idxdoc_tenant_id_colour', 'per-field index exists');
select is(
  (select core.ensure_field_index('tst', 'idxdoc', 'colour')),
  'ix_idxdoc_tenant_id_colour', 'ensure_field_index is idempotent');
select is(
  (select count(*)::int from core.managed_index
    where index_name = 'tst.ix_idxdoc_tenant_id_colour' and kind = 'field'),
  1, 'per-field index is registered as engine-managed');

select throws_ok(
  $$select core.ensure_field_index('tst', 'nope', 'colour')$$,
  null, 'table tst.nope does not exist', 'ensure rejects a missing table');
select throws_ok(
  $$select core.ensure_field_index('tst', 'idxdoc', 'nope')$$,
  null, 'column idxdoc.nope does not exist', 'ensure rejects a missing column');
alter table tst.idxdoc add column payload jsonb;
select throws_ok(
  $$select core.ensure_field_index('tst', 'idxdoc', 'payload')$$,
  null, 'column idxdoc.payload has non-sortable type jsonb', 'ensure rejects a non-sortable type');
select throws_ok(
  $$select core.ensure_field_index('tst', 'idxdoc', 'tenant_id')$$,
  null, 'column tenant_id already has a dedicated access-path index', 'ensure rejects reserved columns');
select throws_ok(
  $$select core.ensure_field_index('tst', 'idxdoc', 'colour;drop')$$,
  null, 'invalid column identifier colour;drop', 'ensure rejects hostile identifiers');

-- drop_field_index --------------------------------------------------------------
select is(
  (select core.drop_field_index('tst', 'idxdoc', 'colour')),
  'ix_idxdoc_tenant_id_colour', 'drop_field_index returns the dropped name');
select is(
  (select count(*)::int from pg_class c
    join pg_namespace n on n.oid = c.relnamespace
    where n.nspname = 'tst' and c.relname = 'ix_idxdoc_tenant_id_colour'),
  0, 'per-field index is gone after drop');
select throws_ok(
  $$select core.drop_field_index('tst', 'idxdoc', 'colour')$$,
  null, 'index tst.ix_idxdoc_tenant_id_colour is not engine-managed; refusing to drop', 'drop refuses unmanaged names');

-- Naming helpers (vectors shared with the Python naming helpers) ------------------
select is(
  (select core.field_index_name('sales_order_item', 'posting_date')),
  'ix_sales_order_item_tenant_id_posting_date', 'field index name vector');
select is(
  (select core.custom_field_index_name('customer', 'tier', 'a1b2c3d4-e5f6-7890-abcd-ef1234567890')),
  'customer_cf_tier_a1b2c3d4', 'custom index name vector');

-- ensure_custom_field_index ---------------------------------------------------------
select core.ensure_field_index('tst', 'idxdoc', 'colour');
insert into core.tenant (id, name, slug)
  values ('11111111-1111-4111-8111-111111111111', 'Idx Test', 'idx-test-173');
insert into meta.customization (tenant_id, target, kind, payload)
  values ('11111111-1111-4111-8111-111111111111', 'tst.Idxdoc', 'custom_field',
    '{"name": "tier", "type": "data", "in_filter": true}');

select throws_ok(
  $$select core.ensure_custom_field_index('tst', 'idxdoc', 'tier', 'data', '11111111-1111-4111-8111-111111111111')$$,
  null, 'table tst.idxdoc is not an active entity table', 'custom ensure rejects tables outside meta.entity');

-- Register tst.idxdoc as an entity so the remaining checks run without module names.
insert into meta.entity (key, module, table_name, label)
  values ('tst.Idxdoc', 'tst', 'tst.idxdoc', 'Idxdoc');
select is(
  (select core.ensure_custom_field_index('tst', 'idxdoc', 'tier', 'data', '11111111-1111-4111-8111-111111111111')),
  'idxdoc_cf_tier_11111111', 'custom ensure returns the tenant-scoped name');
select has_index('tst', 'idxdoc', 'idxdoc_cf_tier_11111111', 'partial expression index exists');
select ok(
  exists (select 1 from pg_statistic_ext where stxname = 'idxdoc_tier_cfstats'),
  'extended statistics object exists for the expression');
select is(
  (select core.ensure_custom_field_index('tst', 'idxdoc', 'tier', 'data', '11111111-1111-4111-8111-111111111111')),
  'idxdoc_cf_tier_11111111', 'custom ensure is idempotent');
select is(
  (select count(*)::int from core.managed_index where kind = 'custom'),
  1, 'custom index is registered as engine-managed');

select throws_ok(
  $$select core.ensure_custom_field_index('tst', 'idxdoc', 'tier', 'int', '11111111-1111-4111-8111-111111111111')$$,
  null, 'custom field tier is not flagged in_filter for tenant 11111111-1111-4111-8111-111111111111', 'custom ensure rejects unflagged fields');
select throws_ok(
  $$select core.ensure_custom_field_index('tst', 'idxdoc', 'tier', 'data', '22222222-2222-4222-8222-222222222222')$$,
  null, 'tenant 22222222-2222-4222-8222-222222222222 does not exist', 'custom ensure rejects unknown tenants');
insert into core.custom_field_index_quota (tenant_id, max_indexes)
  values ('11111111-1111-4111-8111-111111111111', 1);
insert into meta.customization (tenant_id, target, kind, payload)
  values ('11111111-1111-4111-8111-111111111111', 'tst.Idxdoc', 'custom_field',
    '{"name": "region", "type": "data", "in_filter": true}');
select throws_ok(
  $$select core.ensure_custom_field_index('tst', 'idxdoc', 'region', 'data', '11111111-1111-4111-8111-111111111111')$$,
  null, 'per-tenant custom-field index quota exceeded for tenant 11111111-1111-4111-8111-111111111111 (1 indexes)', 'custom ensure enforces the per-tenant cap');
delete from core.custom_field_index_quota where tenant_id = '11111111-1111-4111-8111-111111111111';
insert into meta.customization (tenant_id, target, kind, payload)
  values ('11111111-1111-4111-8111-111111111111', 'tst.Idxdoc', 'custom_field',
    '{"name": "a_very_long_custom_field_name_for_testing_extra", "type": "data", "in_filter": true}');
select throws_ok(
  $$select core.ensure_custom_field_index('tst', 'idxdoc',
    'a_very_long_custom_field_name_for_testing_extra', 'data', '11111111-1111-4111-8111-111111111111')$$,
  null, 'custom-field index name idxdoc_cf_a_very_long_custom_field_name_for_testing_extra_11111111 exceeds 63 bytes; use a shorter field name', 'custom ensure rejects over-long names');
delete from meta.customization
  where tenant_id = '11111111-1111-4111-8111-111111111111'
    and payload ->> 'name' = 'a_very_long_custom_field_name_for_testing_extra';

-- drop_custom_field_index --------------------------------------------------------------
select is(
  (select core.drop_custom_field_index('tst', 'idxdoc', 'tier', '11111111-1111-4111-8111-111111111111')),
  'idxdoc_cf_tier_11111111', 'custom drop returns the dropped name');
select is(
  (select count(*)::int from pg_class c
    join pg_namespace n on n.oid = c.relnamespace
    where n.nspname = 'tst' and c.relname = 'idxdoc_cf_tier_11111111'),
  0, 'partial expression index is gone after drop');
select ok(
  not exists (select 1 from pg_statistic_ext where stxname = 'idxdoc_tier_cfstats'),
  'statistics object goes away with its last index');
select throws_ok(
  $$select core.drop_custom_field_index('tst', 'idxdoc', 'tier', '11111111-1111-4111-8111-111111111111')$$,
  null, 'index tst.idxdoc_cf_tier_11111111 is not engine-managed; refusing to drop', 'custom drop refuses unmanaged names');

-- Orphan sweep ----------------------------------------------------------------------------
select core.ensure_custom_field_index('tst', 'idxdoc', 'tier', 'data', '11111111-1111-4111-8111-111111111111');
select is(
  (select core.drop_orphan_custom_field_indexes()),
  array['ix_idxdoc_tenant_id_colour'],
  'sweep keeps live custom indexes and drops orphaned field indexes');
delete from meta.customization
  where tenant_id = '11111111-1111-4111-8111-111111111111' and payload ->> 'name' = 'tier';
select is(
  (select core.drop_orphan_custom_field_indexes()),
  array['idxdoc_cf_tier_11111111'], 'sweep drops indexes whose customization is gone');

-- Role matrix ----------------------------------------------------------------------------------
select ok(
  not has_function_privilege('erp_engine', 'core.ensure_field_index(text, text, text)', 'execute'),
  'engine cannot create field indexes');
select ok(
  not has_function_privilege('erp_engine', 'core.ensure_custom_field_index(text, text, text, text, uuid)', 'execute'),
  'engine cannot create custom-field indexes');
select ok(
  not has_function_privilege('erp_worker', 'core.ensure_custom_field_index(text, text, text, text, uuid)', 'execute'),
  'worker cannot create custom-field indexes');
select ok(
  has_function_privilege('erp_worker', 'core.drop_custom_field_index(text, text, text, uuid)', 'execute'),
  'worker can drop orphaned custom-field indexes');
select ok(
  has_function_privilege('erp_worker', 'core.propose_custom_field_indexes(bigint)', 'execute'),
  'worker can propose custom-field index candidates');
select ok(
  has_function_privilege('erp_worker', 'core.drop_orphan_custom_field_indexes()', 'execute'),
  'worker can sweep orphans');
select table_privs_are('core', 'managed_index', 'erp_engine', array[]::text[], 'engine has no rights on the registry');
select table_privs_are('core', 'managed_index', 'erp_worker', array[]::text[], 'worker has no direct rights on the registry');

select * from finish();
rollback;
