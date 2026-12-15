-- pgTAP: core.attachment table (migration 0027, issue #34).
-- Tenant-scoped with forced RLS, engine-only grants, lifecycle status
-- constraint. Uses throwaway tenants; rolled back at the end so the
-- shared database stays clean.
begin;
select plan(6);

select has_table('core', 'attachment', 'core.attachment exists');
select columns_are('core', 'attachment',
  array['id', 'tenant_id', 'parent_entity', 'parent_id', 'field_name',
        'storage_key', 'filename', 'content_type', 'size_bytes',
        'checksum_sha256', 'status', 'uploaded_by', 'created_at',
        'attached_at', 'deleted_at'],
  'columns match the contract');
select table_privs_are('core', 'attachment', 'erp_engine',
  array['SELECT', 'INSERT', 'UPDATE', 'DELETE'], 'engine has full DML');
select ok(not has_table_privilege('public', 'core.attachment',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges');

-- Lifecycle constraint
select throws_ok(
  $$insert into core.attachment
      (tenant_id, parent_entity, parent_id, storage_key, filename,
       content_type, size_bytes, status)
    values ('a0a0a0a0-0000-4000-8000-000000000034', 't99.Widget',
      'b0b0b0b0-0000-4000-8000-000000000034', 't/x', 'x.bin',
      'application/octet-stream', 3, 'lost')$$,
  '23514', null::text, 'unknown status is rejected');

select throws_ok(
  $$insert into core.attachment
      (tenant_id, parent_entity, parent_id, storage_key, filename,
       content_type, size_bytes)
    values ('a0a0a0a0-0000-4000-8000-000000000034', 't99.Widget',
      'b0b0b0b0-0000-4000-8000-000000000034', 't/x', 'x.bin',
      'application/octet-stream', -1)$$,
  '23514', null::text, 'negative size is rejected');

select * from finish();
rollback;
