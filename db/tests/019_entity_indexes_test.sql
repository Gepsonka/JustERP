-- pgTAP: index management for sorts, keyset paging and custom-field filters
-- (issue #173, ADR 0006). Uses a scratch tst schema; rolled back at the end
-- so the shared database stays clean.
--
-- Creating, dropping, proposing and sweeping indexes is Python
-- (erp_core.metadata.indexes, issue #362): its tests are
-- packages/erp-core/tests/test_index_management.py. This file keeps the
-- default access-path indexes and asserts no index helper is left in SQL.
begin;
select plan(12);

create schema if not exists tst;
select core.create_entity_table('tst', 'idxdoc', false);
select core.create_entity_table('tst', 'idxitem', true);

-- Default access-path indexes from create_entity_table -----------------------
select has_index('tst', 'idxdoc', 'ix_idxdoc_tenant_id', 'parent has tenant scoping index');
select has_index('tst', 'idxdoc', 'ix_idxdoc_tenant_id_id', 'parent has keyset index');
select has_index('tst', 'idxdoc', 'ix_idxdoc_tenant_id_modified', 'parent has default-sort index');
select has_index('tst', 'idxitem', 'ix_idxitem_tenant_id_id', 'child has keyset index');

-- Backfill over existing entity tables (migration 0024) and the metadata sync
select has_index('core', 'company', 'ix_company_tenant_id_id', 'core.company backfilled keyset index');
select has_index('core', 'company', 'ix_company_tenant_id_modified', 'core.company backfilled default-sort index');
select has_index('core', 'company', 'ix_company_tenant_id_company_name', 'core.company list-view index from the metadata sync');
select has_index('crm', 'customer', 'ix_customer_tenant_id_customer_name', 'crm.customer list-view index from the metadata sync');

-- Registry, quota and proposal tables ------------------------------------------
select has_table('core', 'managed_index', 'the managed-index registry exists');
select has_table('core', 'custom_field_index_quota', 'the per-tenant quota table exists');
select has_table('core', 'custom_field_index_proposal', 'the proposal table exists');

-- No index helper is left in SQL (issue #362) ----------------------------------
select is(
  (select array_agg(p.proname::text order by p.proname)
     from pg_proc p join pg_namespace n on n.oid = p.pronamespace
    where n.nspname = 'core'
      and p.proname in ('ensure_field_index', 'drop_field_index', 'ensure_custom_field_index',
        'drop_custom_field_index', 'propose_custom_field_indexes',
        'drop_orphan_custom_field_indexes', 'field_index_name', 'custom_field_index_name',
        'custom_field_stats_name', '_custom_field_expression', '_assert_simple_identifier')),
  null::text[], 'index management has no SQL functions');

select * from finish();
rollback;
