-- pgTAP: index management for sorts, keyset paging and custom-field filters
-- (issue #173, ADR 0006).
--
-- Creating, dropping, proposing and sweeping indexes is Python
-- (erp_core.metadata.indexes, issue #362): its tests are
-- packages/erp-core/tests/test_index_management.py. This file keeps the
-- default access-path indexes and asserts no index helper is left in SQL.
begin;
select plan(13);

-- Default access paths, which every generated entity table has ------------------
select has_index('crm', 'customer', 'ix_customer_tenant_id', 'a document has the tenant index');
select has_index('crm', 'customer', 'ix_customer_tenant_id_id', 'a document has the keyset index');
select has_index('crm', 'customer', 'ix_customer_tenant_id_modified', 'a document has the default-sort index');
select has_index('sales', 'sales_order_line', 'ix_sales_order_line_tenant_id_id', 'a child row has the keyset index');
select has_index('sales', 'sales_order_line', 'ix_sales_order_line_parent', 'a child row is found by its parent');

-- The metadata sync adds the indexes of list and filter fields
select has_index('core', 'company', 'ix_company_tenant_id_company_name', 'core.company list-view index from the metadata sync');
select has_index('crm', 'customer', 'ix_customer_tenant_id_customer_name', 'crm.customer list-view index from the metadata sync');

-- ... and those of the lists of one status and of a person's own documents (issue #499)
select has_index('crm', 'customer', 'ix_customer_status_list', array['tenant_id', 'status', 'modified_at', 'id'], 'crm.customer has the index of its status lists');
select has_index('crm', 'customer', 'ix_customer_owner_id_list', array['tenant_id', 'owner_id', 'modified_at', 'id'], 'crm.customer has the index of own documents');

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
